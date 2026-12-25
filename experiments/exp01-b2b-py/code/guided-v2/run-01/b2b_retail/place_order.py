"""Unified ``place_order`` entry point: resolve an allocation policy, then dispatch.

``place_order`` is the single order-placement operation. It resolves the policy
that governs the order -- the request's optional ``policy`` override, otherwise
the policy of the order's ``dc_id`` (falling back to the global default) -- and
delegates to the operation that implements it:

- ``ALL_OR_NOTHING`` -> ``submit_po`` with ``allow_split=False``.
- ``SPLIT_ALLOWED`` -> ``submit_po`` with ``allow_split=True``.
- ``FEFO_STRICT`` -> ``reserve_fefo_po``, fed from the order's single ``lines``
  entry or from the flat ``sku_id`` / ``quantity`` / ``unit`` fields.

The delegate's response data is returned unchanged plus ``policy_applied``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from .allocation_policies import (
    ALLOCATION_POLICIES,
    POLICY_FEFO_STRICT,
    POLICY_SPLIT_ALLOWED,
    AllocationPolicyService,
)
from .errors import DomainError
from .lots import LotService, parse_fefo_po_request
from .master_data import MasterDataCatalog
from .purchase_orders import PurchaseOrderService, parse_po_submission
from .validation import optional_choice, optional_non_empty_str
from .vendor_packs import VendorPackBook

#: Request fields a ``FEFO_STRICT`` order passes through to ``reserve_fefo_po``.
FEFO_PASSTHROUGH_FIELDS: tuple[str, ...] = (
    "po_id",
    "store_id",
    "dc_id",
    "unit_price",
    "as_of_date",
    "ttl_days",
    "occurred_at",
    "allow_cross_region",
)

#: The line fields a ``FEFO_STRICT`` order reads from its single line.
FEFO_LINE_FIELDS: tuple[str, ...] = ("sku_id", "quantity", "unit")


class PlaceOrderService:
    """Places one order under the allocation policy resolved for it."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        packs: VendorPackBook,
        purchase_orders: PurchaseOrderService,
        lots: LotService,
        policies: AllocationPolicyService,
    ) -> None:
        self._catalog = catalog
        self._packs = packs
        self._purchase_orders = purchase_orders
        self._lots = lots
        self._policies = policies

    def place(self, request: dict[str, Any]) -> dict[str, Any]:
        """Resolve the order's policy, dispatch it and tag the policy applied."""
        policy = self._resolve_policy(request)
        return {**self._dispatch(policy, request), "policy_applied": policy}

    def _resolve_policy(self, request: dict[str, Any]) -> str:
        """Return the explicit ``policy`` override, else the DC/global policy."""
        explicit = optional_choice(request, "policy", ALLOCATION_POLICIES)
        if explicit is not None:
            return explicit
        return self._policies.resolve_for_dc(
            optional_non_empty_str(request, "dc_id")
        )

    def _dispatch(
        self, policy: str, request: dict[str, Any]
    ) -> dict[str, Any]:
        """Run the operation that implements ``policy`` and return its data."""
        if policy == POLICY_FEFO_STRICT:
            reservation = self._lots.reserve_fefo(
                parse_fefo_po_request(self._catalog, _fefo_request(request))
            )
            return reservation.as_dict()
        submission = parse_po_submission(self._catalog, self._packs, request)
        result = self._purchase_orders.submit(
            replace(
                submission, allow_split=policy == POLICY_SPLIT_ALLOWED
            )
        )
        return result.as_dict()


def _fefo_request(request: dict[str, Any]) -> dict[str, Any]:
    """Return the ``reserve_fefo_po``-shaped request of a ``FEFO_STRICT`` order."""
    fefo = {
        key: request[key]
        for key in FEFO_PASSTHROUGH_FIELDS
        if key in request
    }
    source = _fefo_line_source(request)
    for key in FEFO_LINE_FIELDS:
        if key in source:
            fefo[key] = source[key]
    return fefo


def _fefo_line_source(request: dict[str, Any]) -> dict[str, Any]:
    """Return the single line supplying a ``FEFO_STRICT`` order's SKU fields."""
    raw_lines = request.get("lines")
    if raw_lines is None:
        return request
    if (
        type(raw_lines) is not list
        or len(raw_lines) != 1
        or type(raw_lines[0]) is not dict
    ):
        raise DomainError(
            "VALIDATION",
            "A 'FEFO_STRICT' order requires exactly one entry in 'lines'.",
        )
    return raw_lines[0]
