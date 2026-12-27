"""Unified `place_order` entry point dispatching on the resolved policy.

`place_order` resolves the effective allocation policy (request override, else
`DC:<dc_id>` override, else `GLOBAL`) and delegates to the same parse/reserve
paths the legacy `submit_po` and `reserve_fefo_po` operations use, so behavior
is identical apart from the policy choice and the reported `policy_applied`.
"""

from __future__ import annotations

from typing import Any

from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .dates import optional_iso_date
from .lots import LotService, reserve_fefo_from_request
from .policies import (
    ALLOCATION_POLICIES,
    POLICY_FEFO_STRICT,
    POLICY_SPLIT_ALLOWED,
    AllocationPolicyRegistry,
)
from .replenishment import ReplenishmentService, parse_lines, submit_po_from_request
from .validation import optional_choice, optional_text


def _fefo_fields(request: Request) -> dict[str, Any]:
    """Translate `place_order`'s single-line shorthand into FEFO's direct fields."""
    if request.get("lines") is None:
        return request
    lines = parse_lines(request)
    if len(lines) != 1:
        raise DomainError(
            ERROR_VALIDATION,
            f"'lines' must contain exactly 1 line when policy is '{POLICY_FEFO_STRICT}'.",
        )
    line = lines[0]
    normalized = dict(request)
    normalized["sku_id"] = line.sku_id
    normalized["quantity"] = line.quantity
    normalized["unit"] = line.unit
    if line.supplier_id is not None:
        normalized["supplier_id"] = line.supplier_id
    return normalized


class OrderingService:
    """Single `place_order` entry point over replenishment and FEFO reservation."""

    def __init__(
        self,
        *,
        policies: AllocationPolicyRegistry,
        replenishment: ReplenishmentService,
        lots: LotService,
    ) -> None:
        self._policies = policies
        self._replenishment = replenishment
        self._lots = lots

    def place_order(self, request: Request) -> dict[str, Any]:
        """Submit one order under the resolved allocation policy."""
        dc_id = optional_text(request, "dc_id")
        override = optional_choice(request, "policy", ALLOCATION_POLICIES)
        policy = override if override is not None else self._policies.resolve(dc_id=dc_id)
        # `as_of_date` is validated for every policy so a malformed date is never
        # silently ignored by the non-FEFO paths.
        optional_iso_date(request, "as_of_date")
        if policy == POLICY_FEFO_STRICT:
            data = reserve_fefo_from_request(self._lots, _fefo_fields(request))
        else:
            data = submit_po_from_request(
                self._replenishment,
                request,
                allow_split=policy == POLICY_SPLIT_ALLOWED,
            )
        return {**data, "policy_applied": policy}


# --- operation handlers ---------------------------------------------------


def _place_order(service: OrderingService, request: Request) -> dict[str, Any]:
    return service.place_order(request)


def handlers(service: OrderingService) -> dict[str, Handler]:
    return {"place_order": lambda request: _place_order(service, request)}
