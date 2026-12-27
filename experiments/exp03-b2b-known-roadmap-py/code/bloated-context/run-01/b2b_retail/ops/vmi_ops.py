"""Vendor-managed inventory configuration, consumption, and replenishment.

``set_vmi_config`` registers the replenishment parameters of a supplier, store,
and SKU triple, ``report_store_consumption`` accumulates the daily store
consumption those parameters cap against, and ``vmi_replenish`` reserves DC
stock into a store PO once the requested quantity fits the trailing seven-day
consumption cap. Every rule is validated before the first ledger, credit, or
PO mutation, so a rejected replenishment leaves zero side effects behind.

Module Attributes:
    VMI_CONFIG_NOT_FOUND (str): Error code raised when no VMI config matches.
    RESERVED_STATUS (str): Status of the PO stored by ``vmi_replenish``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.clock import resolve_as_of_date
from b2b_retail.credit import CreditTerms, charge_credit, require_headroom
from b2b_retail.ledger import BucketStock, Transfer, dc_available_bucket, dc_reserved_bucket
from b2b_retail.lookups import require_entity, require_unfrozen_position
from b2b_retail.ordering import require_order_multiple
from b2b_retail.outbox import EventDraft, PO_RESERVED
from b2b_retail.po import LineQuantity, PoDraft
from b2b_retail.po_fulfillment import reject_existing_ids
from b2b_retail.responses import DomainError
from b2b_retail.state import SystemState
from b2b_retail.validation import require_int, require_iso_date, require_non_empty_str
from b2b_retail.vendor_packs import convert_quantity, require_linked_supplier
from b2b_retail.vmi import VmiConfig, max_replenish_each

VMI_CONFIG_NOT_FOUND = "VMI_CONFIG_NOT_FOUND"
RESERVED_STATUS = "RESERVED"


@dataclass(frozen=True)
class ReplenishPlan:
    """Validated VMI replenishment ready to be reserved and stored.

    Attributes:
        po_id (str): Identifier of the store PO to create.
        supplier_id (str): Supplier managing the replenishment.
        store_id (str): Store receiving the replenishment.
        dc_id (str): Distribution center reserving the stock.
        sku_id (str): SKU being replenished.
        quantity_each (int): Validated integral quantity in EACH.
        unit_price (int): Integral unit price taken from the VMI config.
        max_replenish_each (int): Cap derived from trailing consumption.
    """

    po_id: str
    supplier_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    unit_price: int
    max_replenish_each: int

    def total_cost(self) -> int:
        """Compute the integral cost charged to the store.

        Args:
            None.

        Returns:
            int: ``quantity_each * unit_price``.

        Raises:
            None.
        """
        return self.quantity_each * self.unit_price

    def terms(self) -> tuple[CreditTerms, ...]:
        """Build the credit terms charged for the replenished line.

        Args:
            None.

        Returns:
            tuple[CreditTerms, ...]: Single-line credit terms bound to the
            supplier managing the replenishment.

        Raises:
            None.
        """
        return (
            CreditTerms(
                supplier_id=self.supplier_id,
                sku_id=self.sku_id,
                quantity_each=self.quantity_each,
                unit_price=self.unit_price,
            ),
        )

    def to_payload(self) -> dict[str, Any]:
        """Render the public replenishment payload.

        Args:
            None.

        Returns:
            dict[str, Any]: Replenishment summary fields in API order.

        Raises:
            None.
        """
        return {
            "po_id": self.po_id,
            "supplier_id": self.supplier_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "total_cost": self.total_cost(),
            "max_replenish_each": self.max_replenish_each,
            "status": RESERVED_STATUS,
        }


def set_vmi_config(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Register or replace the VMI configuration of a supplier, store, SKU.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with supplier, store, SKU, DC,
            cover_days, and unit_price.

    Returns:
        dict[str, Any]: The stored VMI configuration dictionary.

    Raises:
        DomainError: If an entity is unknown, the supplier is not linked to
            the SKU, or cover_days/unit_price is not a strict int in range.
    """
    supplier_id = require_non_empty_str(request.get("supplier_id"), "supplier_id")
    store = require_entity(state, request, "store")
    dc = require_entity(state, request, "dc")
    sku = require_entity(state, request, "sku")
    require_linked_supplier(state, sku, supplier_id)
    config = VmiConfig(
        supplier_id=supplier_id,
        store_id=store["store_id"],
        sku_id=sku["sku_id"],
        dc_id=dc["dc_id"],
        cover_days=require_int(request.get("cover_days"), "cover_days", 1),
        unit_price=require_int(request.get("unit_price"), "unit_price", 0),
    )
    state.vmi.save_config(config)
    return config.to_dict()


def report_store_consumption(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Accumulate a daily store consumption report for one SKU.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with store_id, sku_id, consumed_each,
            and day.

    Returns:
        dict[str, Any]: The accumulated consumption total of the store, SKU,
        and day.

    Raises:
        DomainError: If an entity is unknown, consumed_each is not a strict int
            greater than zero, or day is not a valid ISO date.
    """
    store = require_entity(state, request, "store")
    sku = require_entity(state, request, "sku")
    consumed_each = require_int(request.get("consumed_each"), "consumed_each", 1)
    day = require_iso_date(request.get("day"), "day")
    total = state.vmi.add_consumption(store["store_id"], sku["sku_id"], day, consumed_each)
    return {
        "store_id": store["store_id"],
        "sku_id": sku["sku_id"],
        "day": day,
        "total_consumed_day_each": total,
    }


def vmi_replenish(state: SystemState, request: dict[str, Any]) -> dict[str, Any]:
    """Reserve DC stock for a store PO capped by trailing consumption.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Request with po_id, supplier, store, SKU,
            quantity, unit, and the optional as_of_date.

    Returns:
        dict[str, Any]: The replenishment summary in RESERVED status.

    Raises:
        DomainError: If the VMI config is missing, the date cannot be resolved,
            the quantity violates the cap or order multiple, the position is
            frozen, DC stock is insufficient, or credit would be exceeded.
    """
    plan = _parse_plan(state, request)
    _apply_plan(state, plan)
    return plan.to_payload()


def _parse_plan(state: SystemState, request: dict[str, Any]) -> ReplenishPlan:
    """Validate every replenishment rule into an immutable plan.

    Args:
        state (SystemState): Owning system state.
        request (dict[str, Any]): Raw vmi_replenish request.

    Returns:
        ReplenishPlan: Validated replenishment ready to be applied.

    Raises:
        DomainError: If any identifier, configuration, quantity, cap, freeze,
            stock, or credit rule fails.
    """
    po_id = require_non_empty_str(request.get("po_id"), "po_id")
    reject_existing_ids(state, (po_id,))
    supplier_id = require_non_empty_str(request.get("supplier_id"), "supplier_id")
    store = require_entity(state, request, "store")
    sku = require_entity(state, request, "sku")
    config = _require_config(state, supplier_id, store["store_id"], sku["sku_id"])
    quantity_each = convert_quantity(state, sku, supplier_id, request)
    max_each = _max_replenish_each(state, config, request)
    _require_replenishable(state, config, quantity_each, max_each)
    plan = ReplenishPlan(
        po_id=po_id,
        supplier_id=supplier_id,
        store_id=store["store_id"],
        dc_id=config.dc_id,
        sku_id=sku["sku_id"],
        quantity_each=quantity_each,
        unit_price=config.unit_price,
        max_replenish_each=max_each,
    )
    require_headroom(state, plan.store_id, plan.terms())
    return plan


def _require_config(
    state: SystemState,
    supplier_id: str,
    store_id: str,
    sku_id: str,
) -> VmiConfig:
    """Load the VMI configuration a replenishment depends on.

    Args:
        state (SystemState): Owning system state.
        supplier_id (str): Supplier identifier.
        store_id (str): Store identifier.
        sku_id (str): SKU identifier.

    Returns:
        VmiConfig: Stored configuration of the triple.

    Raises:
        DomainError: If no configuration exists for the triple.
    """
    config = state.vmi.get_config(supplier_id, store_id, sku_id)
    if config is None:
        raise DomainError(
            VMI_CONFIG_NOT_FOUND,
            f"No VMI config for supplier {supplier_id}, store {store_id}, sku {sku_id}.",
        )
    return config


def _max_replenish_each(
    state: SystemState,
    config: VmiConfig,
    request: dict[str, Any],
) -> int:
    """Compute the replenishment cap from trailing consumption.

    Args:
        state (SystemState): Owning system state.
        config (VmiConfig): Configuration holding the store, SKU, and cover.
        request (dict[str, Any]): Raw request carrying the optional as_of_date.

    Returns:
        int: Maximum replenishable quantity in EACH.

    Raises:
        DomainError: If as_of_date is invalid or neither it nor the clock is
            set.
    """
    as_of_date = resolve_as_of_date(state.clock, request, True)
    trailing = state.vmi.trailing_consumption(config.store_id, config.sku_id, as_of_date)
    return max_replenish_each(trailing, config.cover_days)


def _require_replenishable(
    state: SystemState,
    config: VmiConfig,
    quantity_each: int,
    max_each: int,
) -> None:
    """Reject a quantity above the cap, off-multiple, frozen, or unstocked.

    Args:
        state (SystemState): Owning system state.
        config (VmiConfig): Configuration holding the DC and SKU position.
        quantity_each (int): Converted quantity in EACH.
        max_each (int): Cap derived from trailing consumption.

    Returns:
        None.

    Raises:
        DomainError: If the cap, order multiple, freeze, or stock rule fails.
    """
    if quantity_each > max_each:
        raise DomainError(
            "VMI_CAP_EXCEEDED",
            f"quantity_each {quantity_each} exceeds the VMI cap {max_each}.",
        )
    require_order_multiple(state, config.sku_id, quantity_each)
    require_unfrozen_position(state, config.dc_id, config.sku_id)
    state.ledger.require_balance(
        BucketStock(dc_available_bucket(config.dc_id), config.sku_id),
        quantity_each,
    )


def _apply_plan(state: SystemState, plan: ReplenishPlan) -> None:
    """Reserve stock, charge credit, and store the RESERVED PO.

    Args:
        state (SystemState): Owning system state.
        plan (ReplenishPlan): Validated replenishment to apply.

    Returns:
        None.

    Raises:
        None.
    """
    state.ledger.post_transfer(
        Transfer(
            base_id=f"VMI:{plan.po_id}:{plan.sku_id}",
            from_bucket=dc_available_bucket(plan.dc_id),
            to_bucket=dc_reserved_bucket(plan.dc_id),
            sku_id=plan.sku_id,
            quantity_each=plan.quantity_each,
        )
    )
    charge_credit(state, plan.po_id, plan.store_id, plan.terms())
    state.save_po(_draft(plan), plan.unit_price)
    _record_event(state, plan)


def _record_event(state: SystemState, plan: ReplenishPlan) -> None:
    """Append the PO_RESERVED outbox event of a VMI replenishment.

    Args:
        state (SystemState): Owning system state.
        plan (ReplenishPlan): Validated replenishment that was applied.

    Returns:
        None.

    Raises:
        None.
    """
    state.outbox.append(
        EventDraft(
            event_type=PO_RESERVED,
            entity_id=plan.po_id,
            store_id=plan.store_id,
            dc_id=plan.dc_id,
            sku_id=plan.sku_id,
            quantity_each=plan.quantity_each,
            amount=plan.total_cost(),
        )
    )


def _draft(plan: ReplenishPlan) -> dict[str, Any]:
    """Build the public RESERVED PO dictionary of a replenishment.

    Args:
        plan (ReplenishPlan): Validated replenishment being stored.

    Returns:
        dict[str, Any]: Public PO dictionary usable by ``get_po``,
        ``ingest_wms_dispatch``, and ``cancel_po``.

    Raises:
        None.
    """
    draft = PoDraft(
        po_id=plan.po_id,
        store_id=plan.store_id,
        dc_id=plan.dc_id,
        status=RESERVED_STATUS,
        total_cost=plan.total_cost(),
        lines=(LineQuantity(plan.sku_id, plan.quantity_each),),
    )
    return draft.to_dict()
