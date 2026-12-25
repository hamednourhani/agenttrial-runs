"""Automated replenishment planning: DC/SKU policies, supplier lead times, DRP run.

`ReplenishmentPolicyBook` alone owns the configured `(dc_id, sku_id)`
replenishment parameters and `SupplierLeadTimeBook` alone owns the contracted
`(supplier_id, sku_id)` lead times. `ReplenishmentPlanningService` validates both
administrative operations and owns the deterministic run that turns one DC's
policies into supplier purchase orders: one net inventory position per SKU, a
deterministic supplier ranking, and at most one
`REPL-<dc_id>-<sku_id>-<as_of_date>` supplier PO per SKU and run date.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.clock import BusinessClock, resolve_as_of_date
from b2b_retail.currency import CurrencyService
from b2b_retail.errors import invalid_request
from b2b_retail.inbound import SPO_STATUS_CREATED, SupplierPo, SupplierPoBook
from b2b_retail.ledger import (
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
)
from b2b_retail.lifecycle import LifecycleService
from b2b_retail.master_data import MasterData, Sku
from b2b_retail.order_rules import OrderRulesService
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.region_transfers import RegionTransferBook
from b2b_retail.replenishment import PurchaseOrderBook
from b2b_retail.transfers import DcTransferBook
from b2b_retail.vendor_packs import VendorPackService

# Ranking sentinels: a supplier with no contracted lead time or no USD price
# list entry ranks behind every supplier that has one.
UNKNOWN_LEAD_TIME_DAYS = 999_999
UNKNOWN_PRICE_USD = 999_999_999

# A replenishment-raised supplier PO is identified by the run it came from.
REPLENISHMENT_SPO_PREFIX = "REPL"


def replenishment_spo_id(dc_id: str, sku_id: str, as_of_date: str) -> str:
    """Return the deterministic supplier PO id one run date raises for a SKU."""
    return f"{REPLENISHMENT_SPO_PREFIX}-{dc_id}-{sku_id}-{as_of_date}"


def planned_order_each(needed_each: int, units_per_case: int, moq_each: int) -> int:
    """Round a shortfall up to whole supplier cases, then enforce the MOQ.

    The only order-quantity arithmetic of a replenishment run: `needed_each` is
    covered in whole supplier cases (`units_per_case`) of the chosen supplier and
    the result never falls below that `(sku, supplier)` pair's minimum order
    quantity.
    """
    cases = -(-needed_each // units_per_case)
    return max(moq_each, cases * units_per_case)


@dataclass(frozen=True)
class ReplenishmentPolicyDraft:
    """A shape-validated `set_replenishment_policy` request, before business rules."""

    dc_id: str
    sku_id: str
    min_each: int
    max_each: int
    safety_stock_each: int


@dataclass(frozen=True)
class ReplenishmentPolicy:
    """One `(dc_id, sku_id)` pair's configured replenishment parameters."""

    dc_id: str
    sku_id: str
    min_each: int
    max_each: int
    safety_stock_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "min_each": self.min_each,
            "max_each": self.max_each,
            "safety_stock_each": self.safety_stock_each,
        }


@dataclass(frozen=True)
class SupplierLeadTimeDraft:
    """A shape-validated `set_supplier_lead_time` request, before business rules."""

    supplier_id: str
    sku_id: str
    lead_time_days: int


@dataclass(frozen=True)
class SupplierLeadTime:
    """One `(supplier_id, sku_id)` pair's contracted lead time in days."""

    supplier_id: str
    sku_id: str
    lead_time_days: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "sku_id": self.sku_id,
            "lead_time_days": self.lead_time_days,
        }


@dataclass(frozen=True)
class ReplenishmentRunDraft:
    """A shape-validated `run_replenishment` request, before business rules."""

    dc_id: str
    as_of_date: str | None = None


@dataclass(frozen=True)
class CreatedSpo:
    """One supplier PO a replenishment run raised, with the position behind it."""

    spo_id: str
    sku_id: str
    supplier_id: str
    ordered_each: int
    position_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "spo_id": self.spo_id,
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "ordered_each": self.ordered_each,
            "position_each": self.position_each,
        }


@dataclass(frozen=True)
class ReplenishmentRun:
    """The outcome of one `run_replenishment` run at one DC on one date."""

    dc_id: str
    as_of_date: str
    created_spos: tuple[CreatedSpo, ...]
    skipped_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "as_of_date": self.as_of_date,
            "created_spos": [spo.to_dict() for spo in self.created_spos],
            "skipped_count": self.skipped_count,
        }


class ReplenishmentPolicyBook:
    """Owns every configured `(dc_id, sku_id)` policy; one instance per system."""

    def __init__(self) -> None:
        self._policies: dict[tuple[str, str], ReplenishmentPolicy] = {}

    def set(self, policy: ReplenishmentPolicy) -> ReplenishmentPolicy:
        """Store (overwriting any earlier policy) one pair's parameters."""
        self._policies[(policy.dc_id, policy.sku_id)] = policy
        return policy

    def policies_for_dc(self, dc_id: str) -> tuple[ReplenishmentPolicy, ...]:
        """Return every policy configured at `dc_id`, in ascending `sku_id` order."""
        return tuple(
            sorted(
                (
                    policy
                    for policy in self._policies.values()
                    if policy.dc_id == dc_id
                ),
                key=lambda policy: policy.sku_id,
            )
        )


class SupplierLeadTimeBook:
    """Owns every contracted `(supplier_id, sku_id)` lead time; one per system."""

    def __init__(self) -> None:
        self._lead_times: dict[tuple[str, str], SupplierLeadTime] = {}

    def set(self, lead_time: SupplierLeadTime) -> SupplierLeadTime:
        """Store (overwriting any earlier entry) one pair's lead time."""
        self._lead_times[(lead_time.supplier_id, lead_time.sku_id)] = lead_time
        return lead_time

    def lead_time_days(self, supplier_id: str, sku_id: str) -> int | None:
        """Return a pair's contracted lead time, or None when none is configured."""
        stored = self._lead_times.get((supplier_id, sku_id))
        return None if stored is None else stored.lead_time_days


class ReplenishmentPlanningService:
    """Configures replenishment parameters and runs the deterministic DRP plan."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        policies: ReplenishmentPolicyBook,
        lead_times: SupplierLeadTimeBook,
        supplier_orders: SupplierPoBook,
        purchase_orders: PurchaseOrderBook,
        transfers: DcTransferBook,
        region_transfers: RegionTransferBook,
        vendor_packs: VendorPackService,
        order_rules: OrderRulesService,
        currency: CurrencyService,
        lifecycle: LifecycleService,
        freezes: FreezeRegistry,
        clock: BusinessClock,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._policies = policies
        self._lead_times = lead_times
        self._supplier_orders = supplier_orders
        self._purchase_orders = purchase_orders
        self._transfers = transfers
        self._region_transfers = region_transfers
        self._vendor_packs = vendor_packs
        self._order_rules = order_rules
        self._currency = currency
        self._lifecycle = lifecycle
        self._freezes = freezes
        self._clock = clock

    # -- administrative operations -----------------------------------------
    def set_policy(self, draft: ReplenishmentPolicyDraft) -> ReplenishmentPolicy:
        """Configure one `(dc_id, sku_id)` pair's replenishment parameters."""
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        if draft.min_each > draft.max_each:
            raise invalid_request(
                f"min_each ({draft.min_each}) must not exceed max_each "
                f"({draft.max_each})."
            )
        return self._policies.set(
            ReplenishmentPolicy(
                dc_id=dc.dc_id,
                sku_id=sku.sku_id,
                min_each=draft.min_each,
                max_each=draft.max_each,
                safety_stock_each=draft.safety_stock_each,
            )
        )

    def set_lead_time(self, draft: SupplierLeadTimeDraft) -> SupplierLeadTime:
        """Configure one `(supplier_id, sku_id)` pair's contracted lead time."""
        supplier = self._master_data.require_supplier(draft.supplier_id)
        sku = self._master_data.require_sku(draft.sku_id)
        return self._lead_times.set(
            SupplierLeadTime(
                supplier_id=supplier.supplier_id,
                sku_id=sku.sku_id,
                lead_time_days=draft.lead_time_days,
            )
        )

    # -- the replenishment run ---------------------------------------------
    def run(self, draft: ReplenishmentRunDraft) -> ReplenishmentRun:
        """Raise one supplier PO per SKU whose inventory position fell short.

        Policies are processed in ascending `sku_id` order. A discontinued SKU or
        one frozen at the DC is skipped silently, and so is a SKU whose position
        still covers its `min_each + safety_stock_each` reorder point. A SKU whose
        deterministic `REPL-<dc>-<sku>-<date>` supplier PO already exists is
        counted in `skipped_count` instead of being planned again: the idempotency
        test comes first because the PO that run raised has already lifted the
        position to `max_each + safety_stock_each`, which would otherwise hide
        the repeat.
        """
        dc = self._master_data.require_dc(draft.dc_id)
        as_of_date = resolve_as_of_date(self._clock, draft.as_of_date)
        created: list[CreatedSpo] = []
        skipped_count = 0
        for policy in self._policies.policies_for_dc(dc.dc_id):
            if self._is_skipped(dc.dc_id, policy.sku_id):
                continue
            sku = self._master_data.require_sku(policy.sku_id)
            spo_id = replenishment_spo_id(dc.dc_id, sku.sku_id, as_of_date)
            if self._supplier_orders.exists(spo_id):
                skipped_count += 1
                continue
            position_each = self.position_each(dc.dc_id, sku.sku_id)
            if position_each >= policy.min_each + policy.safety_stock_each:
                continue
            needed_each = (policy.max_each + policy.safety_stock_each) - position_each
            supplier_id = self._select_supplier(sku)
            ordered_each = planned_order_each(
                needed_each,
                self._vendor_packs.resolve(sku, supplier_id).units_per_case,
                self._order_rules.moq_each(sku.sku_id, supplier_id),
            )
            self._supplier_orders.add(
                SupplierPo(
                    spo_id=spo_id,
                    supplier_id=supplier_id,
                    dc_id=dc.dc_id,
                    sku_id=sku.sku_id,
                    ordered_each=ordered_each,
                    received_each=0,
                    status=SPO_STATUS_CREATED,
                )
            )
            created.append(
                CreatedSpo(
                    spo_id=spo_id,
                    sku_id=sku.sku_id,
                    supplier_id=supplier_id,
                    ordered_each=ordered_each,
                    position_each=position_each,
                )
            )
        return ReplenishmentRun(
            dc_id=dc.dc_id,
            as_of_date=as_of_date,
            created_spos=tuple(created),
            skipped_count=skipped_count,
        )

    def position_each(self, dc_id: str, sku_id: str) -> int:
        """Return the net inventory position of one `(dc_id, sku_id)` location.

        The position nets everything already on its way in (open supplier POs,
        in-transit inter-DC and inter-region transfers, outbound-staged stock)
        against what stores are already waiting for (backordered PO lines), on
        top of the DC's available balance.
        """
        return (
            self._ledger.balance(dc_available_bucket(dc_id), sku_id)
            + self._supplier_orders.open_remaining_each(dc_id, sku_id)
            + self._transfers.in_transit_to_each(dc_id, sku_id)
            + self._region_transfers.in_transit_to_each(dc_id, sku_id)
            + self._ledger.balance(dc_outbound_staging_bucket(dc_id), sku_id)
            - self._purchase_orders.backordered_each(dc_id, sku_id)
        )

    def _is_skipped(self, dc_id: str, sku_id: str) -> bool:
        """Report whether a SKU is left out of the run altogether.

        A discontinued SKU and one frozen at the DC are untradable, so the run
        neither plans nor counts them.
        """
        return self._lifecycle.is_discontinued(sku_id) or self._freezes.is_frozen(
            dc_id, sku_id
        )

    def _select_supplier(self, sku: Sku) -> str:
        """Return the best-ranked supplier eligible to supply `sku`.

        Eligibility is the SKU's primary supplier plus every supplier holding a
        registered vendor pack for it; the rank is the contracted lead time, then
        the USD price list entry, each unknown ranking last, then the supplier id
        as the deterministic tie-break.
        """
        return min(
            self._eligible_suppliers(sku),
            key=lambda supplier: self._rank(sku.sku_id, supplier),
        )

    def _eligible_suppliers(self, sku: Sku) -> tuple[str, ...]:
        """Return the SKU's primary supplier first, then its vendor-pack suppliers."""
        return tuple(
            dict.fromkeys(
                (sku.supplier_id, *self._vendor_packs.pack_suppliers(sku.sku_id))
            )
        )

    def _rank(self, sku_id: str, supplier_id: str) -> tuple[int, int, str]:
        """Return the deterministic ranking key of one supplier for one SKU.

        `lead_time_days or 999999` then `usd_price_list_price or 999999999` then
        the supplier id, so a supplier without a contracted lead time or base
        price list entry ranks behind every supplier that has one.
        """
        lead_time_days = self._lead_times.lead_time_days(supplier_id, sku_id)
        price_usd = self._currency.base_unit_price(sku_id, supplier_id)
        return (
            lead_time_days or UNKNOWN_LEAD_TIME_DAYS,
            price_usd or UNKNOWN_PRICE_USD,
            supplier_id,
        )
