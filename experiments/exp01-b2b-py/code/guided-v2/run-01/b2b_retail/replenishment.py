"""Automated DC replenishment planning.

Three configuration surfaces feed one planning run:

``set_replenishment_policy`` stores the ``(dc_id, sku_id)`` min/max/safety
thresholds, ``set_supplier_lead_time`` stores the contracted lead time of a
``(supplier_id, sku_id)`` pair, and ``run_replenishment`` walks one DC's
policies in ascending ``sku_id`` order and raises a supplier purchase order for
every SKU whose net inventory position fell below its replenishment point.

Every rule lives in this module once: the net-position formula
(``ReplenishmentService._position_each``), the deterministic supplier ranking
(``supplier_rank_key``) and the case/MOQ rounding rule (``round_up_to_case``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from .business_clock import BusinessClock
from .currency import BASE_CURRENCY
from .dc_transfers import DcTransferBook
from .errors import DomainError
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
)
from .master_data import MasterDataCatalog
from .models import Sku
from .order_rules import OrderRulesBook
from .price_lists import PricingService
from .purchase_orders import PurchaseOrderBook
from .reconciliation import FreezeBook
from .region_transfers import RegionTransferBook
from .sku_lifecycle import SkuLifecycleBook
from .supplier_receiving import (
    SPO_STATUS_CREATED,
    SupplierPoBook,
    SupplierPurchaseOrder,
    outstanding_each,
)
from .validation import (
    optional_iso_date,
    require_int,
    require_non_empty_str,
)
from .vendor_packs import VendorPackBook

#: Rank of a supplier with no contracted lead time (sorts last on lead time).
UNKNOWN_LEAD_TIME_DAYS = 999999
#: Rank of a supplier with no USD price list entry (sorts last on price).
UNKNOWN_USD_PRICE = 999999999

#: Key of one replenishment policy: ``(dc_id, sku_id)``.
PolicyKey = tuple[str, str]
#: Key of one supplier lead time: ``(supplier_id, sku_id)``.
LeadTimeKey = tuple[str, str]


@dataclass(frozen=True)
class ReplenishmentPolicy:
    """One ``(dc_id, sku_id)`` replenishment policy, quantities in EACH."""

    dc_id: str
    sku_id: str
    min_each: int
    max_each: int
    safety_stock_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "min_each": self.min_each,
            "max_each": self.max_each,
            "safety_stock_each": self.safety_stock_each,
        }


@dataclass(frozen=True)
class SupplierLeadTime:
    """One contracted lead time, in days, of a ``(supplier_id, sku_id)`` pair."""

    supplier_id: str
    sku_id: str
    lead_time_days: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "sku_id": self.sku_id,
            "lead_time_days": self.lead_time_days,
        }


@dataclass(frozen=True)
class ReplenishmentRunDraft:
    """Validated ``run_replenishment`` request fields.

    ``as_of_date`` is ``None`` when the request omitted it, meaning the current
    business date of the clock.
    """

    dc_id: str
    as_of_date: str | None = None


@dataclass(frozen=True)
class ReplenishmentSpo:
    """One supplier purchase order a replenishment run created."""

    spo_id: str
    sku_id: str
    supplier_id: str
    ordered_each: int
    position_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "spo_id": self.spo_id,
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "ordered_each": self.ordered_each,
            "position_each": self.position_each,
        }


@dataclass(frozen=True)
class ReplenishmentRunResult:
    """Outcome of one replenishment run over a DC's configured policies."""

    dc_id: str
    as_of_date: str
    created_spos: tuple[ReplenishmentSpo, ...]
    skipped_count: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "as_of_date": self.as_of_date,
            "created_spos": [spo.as_dict() for spo in self.created_spos],
            "skipped_count": self.skipped_count,
        }


def replenishment_spo_id(dc_id: str, sku_id: str, as_of_date: str) -> str:
    """Return the deterministic supplier PO id of one replenishment line."""
    return f"REPL-{dc_id}-{sku_id}-{as_of_date}"


def round_up_to_case(needed_each: int, units_per_case: int) -> int:
    """Return ``needed_each`` rounded up to a whole number of supplier cases."""
    cases = (needed_each + units_per_case - 1) // units_per_case
    return cases * units_per_case


def supplier_rank_key(
    supplier_id: str, lead_time_days: int | None, usd_price: int | None
) -> tuple[int, int, str]:
    """Return the deterministic ranking key of one eligible supplier.

    Shorter lead times win, then the cheaper USD price list entry, then the
    lexicographically smallest supplier id; a missing lead time or price sorts
    last (``lead_time_days or UNKNOWN_LEAD_TIME_DAYS``).
    """
    return (
        lead_time_days or UNKNOWN_LEAD_TIME_DAYS,
        usd_price or UNKNOWN_USD_PRICE,
        supplier_id,
    )


class ReplenishmentPolicyBook:
    """Per-instance replenishment policies, keyed by ``(dc_id, sku_id)``."""

    def __init__(self) -> None:
        self._policies: dict[PolicyKey, ReplenishmentPolicy] = {}

    def set(self, policy: ReplenishmentPolicy) -> ReplenishmentPolicy:
        """Store ``policy``, replacing any prior policy of the same pair."""
        self._policies[(policy.dc_id, policy.sku_id)] = policy
        return policy

    def policies_for_dc(self, dc_id: str) -> tuple[ReplenishmentPolicy, ...]:
        """Return every policy of ``dc_id`` in ascending ``sku_id`` order."""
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
    """Per-instance contracted lead times, keyed by ``(supplier_id, sku_id)``."""

    def __init__(self) -> None:
        self._lead_times: dict[LeadTimeKey, SupplierLeadTime] = {}

    def set(self, setting: SupplierLeadTime) -> SupplierLeadTime:
        """Store ``setting``, replacing any prior lead time of the pair."""
        self._lead_times[(setting.supplier_id, setting.sku_id)] = setting
        return setting

    def lead_time_for(self, supplier_id: str, sku_id: str) -> int | None:
        """Return the lead time of ``(supplier_id, sku_id)``, or ``None`` unset."""
        setting = self._lead_times.get((supplier_id, sku_id))
        return None if setting is None else setting.lead_time_days


def parse_replenishment_policy(request: dict[str, Any]) -> ReplenishmentPolicy:
    """Validate the field shapes of a ``set_replenishment_policy`` request."""
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    min_each = require_int(request, "min_each", minimum=0)
    max_each = require_int(request, "max_each", minimum=0)
    safety_stock_each = require_int(request, "safety_stock_each", minimum=0)
    if min_each > max_each:
        raise DomainError(
            "VALIDATION",
            f"'min_each' ({min_each}) may not exceed 'max_each' ({max_each}).",
        )
    return ReplenishmentPolicy(
        dc_id=dc_id,
        sku_id=sku_id,
        min_each=min_each,
        max_each=max_each,
        safety_stock_each=safety_stock_each,
    )


def parse_supplier_lead_time(request: dict[str, Any]) -> SupplierLeadTime:
    """Validate the field shapes of a ``set_supplier_lead_time`` request."""
    return SupplierLeadTime(
        supplier_id=require_non_empty_str(request, "supplier_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        lead_time_days=require_int(request, "lead_time_days", minimum=1),
    )


def parse_replenishment_run(request: dict[str, Any]) -> ReplenishmentRunDraft:
    """Validate the field shapes of a ``run_replenishment`` request."""
    return ReplenishmentRunDraft(
        dc_id=require_non_empty_str(request, "dc_id"),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


class ReplenishmentService:
    """Owns replenishment policies, supplier lead times and the planning run."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        policies: ReplenishmentPolicyBook,
        lead_times: SupplierLeadTimeBook,
        supplier_orders: SupplierPoBook,
        purchase_orders: PurchaseOrderBook,
        dc_transfers: DcTransferBook,
        region_transfers: RegionTransferBook,
        freezes: FreezeBook,
        lifecycle: SkuLifecycleBook,
        rules: OrderRulesBook,
        packs: VendorPackBook,
        pricing: PricingService,
        clock: BusinessClock,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._policies = policies
        self._lead_times = lead_times
        self._supplier_orders = supplier_orders
        self._purchase_orders = purchase_orders
        self._dc_transfers = dc_transfers
        self._region_transfers = region_transfers
        self._freezes = freezes
        self._lifecycle = lifecycle
        self._rules = rules
        self._packs = packs
        self._pricing = pricing
        self._clock = clock

    # -- configuration ---------------------------------------------------

    def set_policy(self, policy: ReplenishmentPolicy) -> ReplenishmentPolicy:
        """Validate the registered DC and SKU, then store (or replace) ``policy``."""
        self._catalog.get_dc(policy.dc_id)
        sku = self._catalog.get_sku(policy.sku_id)
        return self._policies.set(
            ReplenishmentPolicy(
                dc_id=policy.dc_id,
                sku_id=sku.sku_id,
                min_each=policy.min_each,
                max_each=policy.max_each,
                safety_stock_each=policy.safety_stock_each,
            )
        )

    def set_lead_time(self, setting: SupplierLeadTime) -> SupplierLeadTime:
        """Validate the registered supplier and SKU, then store ``setting``."""
        self._catalog.get_supplier(setting.supplier_id)
        sku = self._catalog.get_sku(setting.sku_id)
        return self._lead_times.set(
            SupplierLeadTime(
                supplier_id=setting.supplier_id,
                sku_id=sku.sku_id,
                lead_time_days=setting.lead_time_days,
            )
        )

    # -- planning run ----------------------------------------------------

    def run(self, draft: ReplenishmentRunDraft) -> ReplenishmentRunResult:
        """Plan and create supplier POs for one DC's configured policies.

        Discontinued and frozen SKUs are skipped silently. Otherwise the
        deterministic ``REPL-<dc>-<sku>-<date>`` id is the "already planned for
        this date" marker: when a supplier PO already carries it, the pair is
        reported in ``skipped_count`` and left untouched, so re-running the same
        date is idempotent even though that open SPO is part of the position.
        """
        dc = self._catalog.get_dc(draft.dc_id)
        as_of_date = self._clock.as_of_date(draft.as_of_date)
        created: list[ReplenishmentSpo] = []
        skipped_count = 0
        for policy in self._policies.policies_for_dc(dc.dc_id):
            sku = self._catalog.get_sku(policy.sku_id)
            if self._skips(dc.dc_id, sku):
                continue
            spo_id = replenishment_spo_id(dc.dc_id, sku.sku_id, as_of_date)
            # The deterministic id marks the pair as already planned for this
            # date, so a re-run reports it as skipped rather than re-planning.
            if self._supplier_orders.has(spo_id):
                skipped_count += 1
                continue
            position_each = self._position_each(dc.dc_id, sku.sku_id)
            if position_each >= policy.min_each + policy.safety_stock_each:
                continue
            needed_each = (
                policy.max_each + policy.safety_stock_each - position_each
            )
            supplier_id = self._select_supplier(sku)
            upc = self._packs.resolve(sku, supplier_id).units_per_case
            moq = self._rules.moq_for(sku.sku_id, supplier_id)
            order_each = max(moq, round_up_to_case(needed_each, upc))
            self._supplier_orders.add(
                SupplierPurchaseOrder(
                    spo_id=spo_id,
                    supplier_id=supplier_id,
                    dc_id=dc.dc_id,
                    sku_id=sku.sku_id,
                    ordered_each=order_each,
                    received_each=0,
                    status=SPO_STATUS_CREATED,
                )
            )
            created.append(
                ReplenishmentSpo(
                    spo_id=spo_id,
                    sku_id=sku.sku_id,
                    supplier_id=supplier_id,
                    ordered_each=order_each,
                    position_each=position_each,
                )
            )
        return ReplenishmentRunResult(
            dc_id=dc.dc_id,
            as_of_date=as_of_date,
            created_spos=tuple(created),
            skipped_count=skipped_count,
        )

    def _skips(self, dc_id: str, sku: Sku) -> bool:
        """Return True when ``sku`` is out of scope at ``dc_id``."""
        return self._lifecycle.is_discontinued(sku.sku_id) or (
            self._freezes.is_frozen(dc_id, sku.sku_id)
        )

    def _position_each(self, dc_id: str, sku_id: str) -> int:
        """Return the net inventory position of ``(dc_id, sku_id)`` in EACH."""
        available = self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        open_spo = sum(
            outstanding_each(order)
            for order in self._supplier_orders.inbound_orders_at(dc_id, sku_id)
        )
        inbound_transfer = sum(
            transfer.quantity_each
            for transfer in self._dc_transfers.in_transit_to(dc_id, sku_id)
        ) + self._region_transfers.in_transit_inbound_each((dc_id,), sku_id)
        staged = self._ledger.balance(
            dc_outbound_staging_bucket(dc_id), sku_id
        )
        backordered = self._purchase_orders.backordered_each_at(dc_id, sku_id)
        return (
            available + open_spo + inbound_transfer + staged - backordered
        )

    def _select_supplier(self, sku: Sku) -> str:
        """Return the top-ranked eligible supplier of ``sku``."""
        eligible = self._eligible_suppliers(sku)
        return min(
            eligible,
            key=lambda supplier_id: supplier_rank_key(
                supplier_id,
                self._lead_times.lead_time_for(supplier_id, sku.sku_id),
                self._pricing.price_or_none(
                    sku.sku_id, supplier_id, BASE_CURRENCY
                ),
            ),
        )

    def _eligible_suppliers(self, sku: Sku) -> Sequence[str]:
        """Return the SKU's primary supplier plus every vendor-pack supplier."""
        supplier_ids: list[str] = [sku.supplier_id]
        for pack in self._packs.packs_for_sku(sku.sku_id):
            if pack.supplier_id not in supplier_ids:
                supplier_ids.append(pack.supplier_id)
        return supplier_ids
