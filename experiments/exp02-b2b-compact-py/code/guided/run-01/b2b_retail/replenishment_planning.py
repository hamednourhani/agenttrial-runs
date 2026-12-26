"""Automated DC replenishment planning: policies, lead times, and planning runs.

`ReplenishmentPlanningService` owns the per-`(dc_id, sku_id)` replenishment
policy, the per-`(supplier_id, sku_id)` contracted lead time, and the single
planning run that turns both into deterministic supplier POs (`REPL-...`).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .clock import BusinessClock, resolve_as_of_date
from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .dates import optional_iso_date
from .fx import CurrencyService
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_outbound_staging_bucket,
)
from .master_data import MasterData
from .money import BASE_CURRENCY
from .order_rules import OrderRules
from .receiving import ReceivingService
from .reconciliation import FreezeRegistry
from .region_transfers import RegionTransferService
from .replenishment import ReplenishmentService
from .sku_lifecycle import SkuLifecycleRegistry
from .transfers import TransferService
from .validation import (
    require_non_negative_int,
    require_positive_int,
    require_text,
)

# Ranking fallbacks: a supplier without a contracted lead time (or without a
# price-list entry in the base currency) sorts last on that criterion.
NO_LEAD_TIME_RANK = 999999
NO_PRICE_RANK = 999999999


@dataclass(frozen=True)
class ReplenishmentPolicy:
    """Replenishment parameters of one `(dc_id, sku_id)` pair, in EACH."""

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
class SupplierLeadTime:
    """Contracted lead time (days) of one `(supplier_id, sku_id)` pair."""

    supplier_id: str
    sku_id: str
    lead_time_days: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "supplier_id": self.supplier_id,
            "sku_id": self.sku_id,
            "lead_time_days": self.lead_time_days,
        }


class ReplenishmentPlanningService:
    """Replenishment policies, supplier lead times, and the planning run."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        receiving: ReceivingService,
        replenishment: ReplenishmentService,
        transfers: TransferService,
        region_transfers: RegionTransferService,
        order_rules: OrderRules,
        lifecycle: SkuLifecycleRegistry,
        currency: CurrencyService,
        clock: BusinessClock,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._receiving = receiving
        self._replenishment = replenishment
        self._transfers = transfers
        self._region_transfers = region_transfers
        self._order_rules = order_rules
        self._lifecycle = lifecycle
        self._currency = currency
        self._clock = clock
        self._policies: dict[tuple[str, str], ReplenishmentPolicy] = {}
        self._lead_times: dict[tuple[str, str], SupplierLeadTime] = {}

    # --- configuration ----------------------------------------------------

    def set_policy(
        self,
        *,
        dc_id: str,
        sku_id: str,
        min_each: int,
        max_each: int,
        safety_stock_each: int,
    ) -> dict[str, Any]:
        """Create or overwrite the replenishment policy of `(dc_id, sku_id)`."""
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        if min_each > max_each:
            raise DomainError(
                ERROR_VALIDATION,
                f"'min_each' ({min_each}) must not exceed 'max_each' ({max_each}).",
            )
        policy = ReplenishmentPolicy(
            dc_id=dc_id,
            sku_id=sku.sku_id,
            min_each=min_each,
            max_each=max_each,
            safety_stock_each=safety_stock_each,
        )
        self._policies[(dc_id, sku.sku_id)] = policy
        return policy.to_dict()

    def set_lead_time(
        self, *, supplier_id: str, sku_id: str, lead_time_days: int
    ) -> dict[str, Any]:
        """Create or overwrite the contracted lead time of `(supplier_id, sku_id)`."""
        self._master.require_supplier(supplier_id)
        sku = self._master.require_sku(sku_id)
        lead_time = SupplierLeadTime(
            supplier_id=supplier_id,
            sku_id=sku.sku_id,
            lead_time_days=lead_time_days,
        )
        self._lead_times[(supplier_id, sku.sku_id)] = lead_time
        return lead_time.to_dict()

    # --- planning run -----------------------------------------------------

    def run(self, *, dc_id: str, as_of_date: str | None) -> dict[str, Any]:
        """Plan replenishment SPOs for every configured SKU of one DC."""
        resolved_as_of = resolve_as_of_date(as_of_date, self._clock)
        self._master.require_dc(dc_id)
        created_spos: list[dict[str, Any]] = []
        skipped_count = 0
        for policy in self._policies_for_dc(dc_id):
            if self._is_skipped(dc_id, policy.sku_id):
                continue
            spo_id = self._spo_id(dc_id, policy.sku_id, resolved_as_of)
            # Idempotency is decided by the deterministic SPO id alone: a SKU
            # already planned for this business date is counted as skipped,
            # even though its own planned order lifts the position.
            if self._receiving.has_order(spo_id):
                skipped_count += 1
                continue
            position_each = self._position_each(dc_id, policy.sku_id)
            if position_each >= policy.min_each + policy.safety_stock_each:
                continue
            needed_each = policy.max_each + policy.safety_stock_each - position_each
            supplier_id = self._select_supplier(policy.sku_id)
            ordered_each = self._order_each(policy.sku_id, supplier_id, needed_each)
            self._receiving.record_planned_order(
                spo_id=spo_id,
                supplier_id=supplier_id,
                dc_id=dc_id,
                sku_id=policy.sku_id,
                ordered_each=ordered_each,
            )
            created_spos.append(
                {
                    "spo_id": spo_id,
                    "sku_id": policy.sku_id,
                    "supplier_id": supplier_id,
                    "ordered_each": ordered_each,
                    "position_each": position_each,
                }
            )
        return {
            "dc_id": dc_id,
            "as_of_date": resolved_as_of,
            "created_spos": created_spos,
            "skipped_count": skipped_count,
        }

    def _policies_for_dc(self, dc_id: str) -> tuple[ReplenishmentPolicy, ...]:
        """Configured policies of `dc_id` in ascending `sku_id` order."""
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

    def _is_skipped(self, dc_id: str, sku_id: str) -> bool:
        """Discontinued SKUs and frozen locations are silently out of scope."""
        if self._lifecycle.is_discontinued(sku_id):
            return True
        return self._freezes.is_frozen(dc_id, sku_id)

    def _spo_id(self, dc_id: str, sku_id: str, as_of_date: str) -> str:
        """The deterministic supplier-PO id of one planned replenishment."""
        return f"REPL-{dc_id}-{sku_id}-{as_of_date}"

    def _position_each(self, dc_id: str, sku_id: str) -> int:
        """Net inventory position: on hand plus inbound, minus backordered."""
        return (
            self._ledger.balance(dc_available_bucket(dc_id), sku_id)
            + self._receiving.inbound_each(dc_id, sku_id)
            + self._inbound_transfer_each(dc_id, sku_id)
            + self._ledger.balance(dc_outbound_staging_bucket(dc_id), sku_id)
            - self._replenishment.backordered_each(dc_id, sku_id)
        )

    def _inbound_transfer_each(self, dc_id: str, sku_id: str) -> int:
        """In-transit inter-DC plus inter-region transfers inbound to `dc_id`."""
        inter_dc = self._transfers.in_transit_in_each(dc_id, sku_id)
        inter_region = self._region_transfers.in_transit_in_each(dc_id, sku_id)
        return inter_dc + inter_region

    def _select_supplier(self, sku_id: str) -> str:
        """Top-ranked eligible supplier: best lead time, then price, then id."""
        sku = self._master.require_sku(sku_id)
        eligible = (
            sku.supplier_id,
            *self._master.vendor_pack_supplier_ids(sku.sku_id),
        )
        return min(
            eligible,
            key=lambda supplier_id: self._supplier_rank(sku.sku_id, supplier_id),
        )

    def _supplier_rank(self, sku_id: str, supplier_id: str) -> tuple[int, int, str]:
        """Deterministic supplier rank `(lead_time_days, usd_price, supplier_id)`."""
        lead_time = self._lead_times.get((supplier_id, sku_id))
        price = self._currency.price_list_price(
            sku_id=sku_id, supplier_id=supplier_id, currency=BASE_CURRENCY
        )
        return (
            lead_time.lead_time_days if lead_time is not None else NO_LEAD_TIME_RANK,
            price if price is not None else NO_PRICE_RANK,
            supplier_id,
        )

    def _order_each(self, sku_id: str, supplier_id: str, needed_each: int) -> int:
        """Round `needed_each` up to whole supplier cases and enforce the MOQ."""
        units_per_case = self._master.resolve_pack(sku_id, supplier_id).units_per_case
        moq_each = self._order_rules.moq_each(sku_id, supplier_id)
        cases = (needed_each + units_per_case - 1) // units_per_case
        return max(moq_each, cases * units_per_case)

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every replenishment policy and supplier lead time."""
        return copy.deepcopy(
            {"policies": self._policies, "lead_times": self._lead_times}
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace both planning registries with fresh deep copies of `snapshot`."""
        state = copy.deepcopy(snapshot)
        self._policies = state["policies"]
        self._lead_times = state["lead_times"]


# --- operation handlers ---------------------------------------------------


def _set_replenishment_policy(
    service: ReplenishmentPlanningService, request: Request
) -> dict[str, Any]:
    return service.set_policy(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        min_each=require_non_negative_int(request.get("min_each"), "min_each"),
        max_each=require_non_negative_int(request.get("max_each"), "max_each"),
        safety_stock_each=require_non_negative_int(
            request.get("safety_stock_each"), "safety_stock_each"
        ),
    )


def _set_supplier_lead_time(
    service: ReplenishmentPlanningService, request: Request
) -> dict[str, Any]:
    return service.set_lead_time(
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        lead_time_days=require_positive_int(
            request.get("lead_time_days"), "lead_time_days"
        ),
    )


def _run_replenishment(
    service: ReplenishmentPlanningService, request: Request
) -> dict[str, Any]:
    return service.run(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        as_of_date=optional_iso_date(request, "as_of_date"),
    )


def handlers(service: ReplenishmentPlanningService) -> dict[str, Handler]:
    return {
        "set_replenishment_policy": lambda request: _set_replenishment_policy(
            service, request
        ),
        "set_supplier_lead_time": lambda request: _set_supplier_lead_time(
            service, request
        ),
        "run_replenishment": lambda request: _run_replenishment(service, request),
    }
