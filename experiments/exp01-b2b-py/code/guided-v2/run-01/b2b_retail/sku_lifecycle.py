"""SKU lifecycle (discontinuation) and substitution rules.

A SKU starts ``ACTIVE``. ``discontinue_sku`` retires it (optionally naming a
replacement SKU) and every later order for a retired SKU is rejected, while the
orders, dispatches, receipts, cancellations and RMAs that already exist keep
working unchanged. ``set_substitution`` attaches an ordered priority list of
substitute SKUs, each with a ``ratio`` telling how many substitute ``EACH``
fulfil one original ``EACH``.

This module owns both halves of that lifecycle state (``SkuLifecycleBook``), the
single substitutable-ATP formula (``SubstitutableAtpService``), and the single
substitution planner (``SubstitutionPlan``) that ``submit_po`` uses to cover the
shortfall of a requested SKU with substitutes in priority order.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
from typing import Any

from .errors import DomainError
from .ledger import StockLedger, dc_available_bucket
from .master_data import MasterDataCatalog
from .order_rules import OrderRulesBook, floor_to_multiple
from .reconciliation import FreezeBook
from .validation import (
    optional_non_empty_str,
    require_int,
    require_non_empty_str,
    require_non_empty_text,
)

#: Status of a SKU that may still be ordered.
SKU_STATUS_ACTIVE = "ACTIVE"
#: Status of a SKU retired by ``discontinue_sku``.
SKU_STATUS_DISCONTINUED = "DISCONTINUED"


@dataclass(frozen=True)
class SkuDiscontinuation:
    """A SKU's retirement, plus the optional replacement SKU it points at."""

    sku_id: str
    replacement_sku_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "status": SKU_STATUS_DISCONTINUED,
            "replacement_sku_id": self.replacement_sku_id,
        }


@dataclass(frozen=True)
class Substitution:
    """One substitute SKU and the ratio of substitute EACH per original EACH."""

    sku_id: str
    ratio: int

    def as_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "ratio": self.ratio}


@dataclass(frozen=True)
class SkuSubstitutions:
    """A SKU's ordered substitute priority list."""

    sku_id: str
    substitutes: tuple[Substitution, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "substitutes": [entry.as_dict() for entry in self.substitutes],
        }


@dataclass(frozen=True)
class SubstitutionApplication:
    """How much of one requested SKU a single substitute SKU ended up covering."""

    original_sku_id: str
    substitute_sku_id: str
    original_equiv_each: int
    substitute_each: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "original_sku_id": self.original_sku_id,
            "substitute_sku_id": self.substitute_sku_id,
            "original_equiv_each": self.original_equiv_each,
            "substitute_each": self.substitute_each,
        }


@dataclass(frozen=True)
class PlannedFulfilment:
    """Direct EACH of a requested SKU plus the substitutions covering its shortfall."""

    direct_each: int
    substitutions: tuple[SubstitutionApplication, ...]


@dataclass(frozen=True)
class SubstitutableAtpQuery:
    """Validated ``get_substitutable_atp`` request fields."""

    dc_id: str
    sku_id: str


@dataclass(frozen=True)
class SubstitutableAtpSnapshot:
    """Read-only substitute-inclusive ATP of one ``(dc_id, sku_id)`` pair, in EACH."""

    dc_id: str
    sku_id: str
    direct_available_each: int
    substitute_available_equiv_each: int

    @property
    def total_available_equiv_each(self) -> int:
        """Return the direct plus substitute-equivalent availability."""
        return self.direct_available_each + self.substitute_available_equiv_each

    def as_dict(self) -> dict[str, Any]:
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "direct_available_each": self.direct_available_each,
            "substitute_available_equiv_each": self.substitute_available_equiv_each,
            "total_available_equiv_each": self.total_available_equiv_each,
        }


class SkuLifecycleBook:
    """Per-instance owner of SKU discontinuations and substitution lists."""

    def __init__(self) -> None:
        self._discontinued: dict[str, str | None] = {}
        self._substitutions: dict[str, tuple[Substitution, ...]] = {}

    # -- discontinuation ------------------------------------------------

    def status_of(self, sku_id: str) -> str:
        """Return the lifecycle status of ``sku_id``."""
        return (
            SKU_STATUS_DISCONTINUED
            if sku_id in self._discontinued
            else SKU_STATUS_ACTIVE
        )

    def is_discontinued(self, sku_id: str) -> bool:
        """Return True when ``sku_id`` has been discontinued."""
        return self.status_of(sku_id) == SKU_STATUS_DISCONTINUED

    def replacement_for(self, sku_id: str) -> str | None:
        """Return the replacement SKU named when ``sku_id`` was discontinued."""
        return self._discontinued.get(sku_id)

    def discontinue(
        self, discontinuation: SkuDiscontinuation
    ) -> SkuDiscontinuation:
        """Retire a SKU, rejecting a second retirement or a retired replacement."""
        if self.is_discontinued(discontinuation.sku_id):
            raise DomainError(
                "INVALID_STATE",
                f"SKU '{discontinuation.sku_id}' is already discontinued.",
            )
        replacement = discontinuation.replacement_sku_id
        if replacement is not None and self.is_discontinued(replacement):
            raise DomainError(
                "INVALID_STATE",
                f"Replacement SKU '{replacement}' is itself discontinued.",
            )
        self._discontinued[discontinuation.sku_id] = replacement
        return discontinuation

    def assert_not_discontinued(self, sku_id: str) -> None:
        """Reject any new demand for a discontinued SKU."""
        if not self.is_discontinued(sku_id):
            return
        replacement = self.replacement_for(sku_id)
        hint = (
            f" Use replacement SKU '{replacement}'."
            if replacement is not None
            else ""
        )
        raise DomainError(
            "INVALID_STATE", f"SKU '{sku_id}' is discontinued.{hint}"
        )

    # -- substitutions ---------------------------------------------------

    def substitutes_for(self, sku_id: str) -> tuple[Substitution, ...]:
        """Return the configured substitute priority list of ``sku_id``."""
        return self._substitutions.get(sku_id, ())

    def set_substitutions(self, policy: SkuSubstitutions) -> SkuSubstitutions:
        """Store ``policy``, replacing any prior substitute list of that SKU."""
        self._substitutions[policy.sku_id] = policy.substitutes
        return policy

    # -- shared eligibility rule ----------------------------------------

    def is_orderable(self, dc_id: str, sku_id: str, freezes: FreezeBook) -> bool:
        """Return True when ``sku_id`` may still be sourced at ``dc_id``.

        The single "may this SKU still be traded at this DC" rule, shared by the
        substitutable-ATP query and the substitution planner: a discontinued or
        frozen SKU contributes no availability.
        """
        return not self.is_discontinued(sku_id) and not freezes.is_frozen(
            dc_id, sku_id
        )


def parse_discontinuation(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> SkuDiscontinuation:
    """Validate a ``discontinue_sku`` request against the catalog."""
    sku_id = require_non_empty_str(request, "sku_id")
    replacement_sku_id = optional_non_empty_str(request, "replacement_sku_id")
    sku = catalog.get_sku(sku_id)
    if replacement_sku_id is not None:
        if replacement_sku_id == sku.sku_id:
            raise DomainError(
                "VALIDATION",
                f"SKU '{sku.sku_id}' cannot be its own replacement.",
            )
        catalog.get_sku(replacement_sku_id)
    return SkuDiscontinuation(
        sku_id=sku.sku_id, replacement_sku_id=replacement_sku_id
    )


def parse_sku_substitutions(
    catalog: MasterDataCatalog,
    lifecycle: SkuLifecycleBook,
    request: dict[str, Any],
) -> SkuSubstitutions:
    """Validate a ``set_substitution`` request against the catalog and lifecycle."""
    sku_id = require_non_empty_str(request, "sku_id")
    sku = catalog.get_sku(sku_id)
    substitutes = _parse_substitutes(catalog, sku.sku_id, request)
    for substitute in substitutes:
        lifecycle.assert_not_discontinued(substitute.sku_id)
    return SkuSubstitutions(sku_id=sku.sku_id, substitutes=substitutes)


def _parse_substitutes(
    catalog: MasterDataCatalog, sku_id: str, request: dict[str, Any]
) -> tuple[Substitution, ...]:
    """Validate ``substitutes``: a non-empty, unique list of registered SKUs."""
    raw_substitutes = request.get("substitutes")
    if type(raw_substitutes) is not list or not raw_substitutes:
        raise DomainError("VALIDATION", "'substitutes' must be a non-empty list.")
    substitutes: list[Substitution] = []
    seen: set[str] = set()
    for index, raw_entry in enumerate(raw_substitutes):
        label = f"substitutes[{index}]"
        if type(raw_entry) is not dict:
            raise DomainError("VALIDATION", f"'{label}' must be an object.")
        substitute_sku_id = require_non_empty_text(
            raw_entry.get("sku_id"), f"{label}.sku_id"
        )
        ratio = require_int(raw_entry, "ratio", minimum=1)
        if substitute_sku_id == sku_id:
            raise DomainError(
                "VALIDATION", f"SKU '{sku_id}' cannot substitute itself."
            )
        if substitute_sku_id in seen:
            raise DomainError(
                "VALIDATION",
                f"'substitutes' must not repeat sku '{substitute_sku_id}'.",
            )
        seen.add(substitute_sku_id)
        catalog.get_sku(substitute_sku_id)
        substitutes.append(
            Substitution(sku_id=substitute_sku_id, ratio=ratio)
        )
    return tuple(substitutes)


def parse_substitutable_atp_query(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> SubstitutableAtpQuery:
    """Validate a ``get_substitutable_atp`` request against the catalog."""
    dc_id = require_non_empty_str(request, "dc_id")
    sku_id = require_non_empty_str(request, "sku_id")
    catalog.get_dc(dc_id)
    sku = catalog.get_sku(sku_id)
    return SubstitutableAtpQuery(dc_id=dc_id, sku_id=sku.sku_id)


class SubstitutableAtpService:
    """Reports substitute-inclusive availability for one ``(dc_id, sku_id)``."""

    def __init__(
        self,
        *,
        ledger: StockLedger,
        freezes: FreezeBook,
        lifecycle: SkuLifecycleBook,
    ) -> None:
        self._ledger = ledger
        self._freezes = freezes
        self._lifecycle = lifecycle

    def query(self, query: SubstitutableAtpQuery) -> SubstitutableAtpSnapshot:
        """Return the direct plus substitute-equivalent availability, read-only."""
        return SubstitutableAtpSnapshot(
            dc_id=query.dc_id,
            sku_id=query.sku_id,
            direct_available_each=self._available_each(
                query.dc_id, query.sku_id
            ),
            substitute_available_equiv_each=sum(
                self._available_each(query.dc_id, substitute.sku_id)
                // substitute.ratio
                for substitute in self._lifecycle.substitutes_for(query.sku_id)
            ),
        )

    def _available_each(self, dc_id: str, sku_id: str) -> int:
        """Return the tradable available balance of one SKU at one DC (0 when retired)."""
        if not self._lifecycle.is_orderable(dc_id, sku_id, self._freezes):
            return 0
        return max(
            0, self._ledger.balance(dc_available_bucket(dc_id), sku_id)
        )


class SubstitutionPlan:
    """Plans the fulfilment of one submission's lines at one DC.

    Direct stock of the requested SKU is taken first (floored to its order
    multiple); whatever is still short is covered by the SKU's configured
    substitutes in priority order, each rounded down so its *substitute* EACH is
    a whole multiple of the substitute's own order multiple. The plan tracks the
    DC's available balance per SKU in a local simulated index, so several lines
    competing for the same substitute can never over-allocate it.
    """

    def __init__(
        self,
        *,
        dc_id: str,
        ledger: StockLedger,
        freezes: FreezeBook,
        rules: OrderRulesBook,
        lifecycle: SkuLifecycleBook,
    ) -> None:
        self._dc_id = dc_id
        self._ledger = ledger
        self._freezes = freezes
        self._rules = rules
        self._lifecycle = lifecycle
        self._balance: dict[str, int] = {}

    def add_line(self, sku_id: str, quantity_each: int) -> PlannedFulfilment:
        """Plan the coverage of one requested line, rejecting an uncoverable shortfall."""
        direct_each = self._direct_each(sku_id, quantity_each)
        self._consume(sku_id, direct_each)
        remaining_equiv = quantity_each - direct_each
        applications: list[SubstitutionApplication] = []
        for substitute in self._lifecycle.substitutes_for(sku_id):
            if remaining_equiv == 0:
                break
            taken_equiv, taken_sub = self._substitute_take(
                substitute, remaining_equiv
            )
            if taken_equiv == 0:
                continue
            self._consume(substitute.sku_id, taken_sub)
            applications.append(
                SubstitutionApplication(
                    original_sku_id=sku_id,
                    substitute_sku_id=substitute.sku_id,
                    original_equiv_each=taken_equiv,
                    substitute_each=taken_sub,
                )
            )
            remaining_equiv -= taken_equiv
        if remaining_equiv > 0:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"DC '{self._dc_id}' cannot cover sku '{sku_id}': "
                f"{remaining_equiv} EACH remain unfulfilled by stock or substitutes.",
            )
        return PlannedFulfilment(
            direct_each=direct_each, substitutions=tuple(applications)
        )

    def _direct_each(self, sku_id: str, requested_each: int) -> int:
        """Return the requested SKU's own stock allocation, floored to its multiple."""
        if not self._lifecycle.is_orderable(
            self._dc_id, sku_id, self._freezes
        ):
            return 0
        return floor_to_multiple(
            min(requested_each, self._balance_of(sku_id)),
            self._rules.order_multiple_for(sku_id),
        )

    def _substitute_take(
        self, substitute: Substitution, remaining_equiv: int
    ) -> tuple[int, int]:
        """Return the equivalent and substitute EACH one substitute can cover.

        The equivalent quantity is capped by the substitute's available stock
        (``available // ratio``) and reduced to the largest value whose
        ``equivalent * ratio`` substitute EACH is a whole multiple of the
        substitute SKU's ``order_multiple_each``.
        """
        if not self._lifecycle.is_orderable(
            self._dc_id, substitute.sku_id, self._freezes
        ):
            return 0, 0
        ratio = substitute.ratio
        multiple = self._rules.order_multiple_for(substitute.sku_id)
        step = multiple // gcd(multiple, ratio)
        max_equiv = min(
            remaining_equiv, self._balance_of(substitute.sku_id) // ratio
        )
        take_equiv = (max_equiv // step) * step
        return take_equiv, take_equiv * ratio

    def _balance_of(self, sku_id: str) -> int:
        """Return the simulated available balance of ``sku_id`` at the DC."""
        if sku_id not in self._balance:
            self._balance[sku_id] = max(
                0,
                self._ledger.balance(
                    dc_available_bucket(self._dc_id), sku_id
                ),
            )
        return self._balance[sku_id]

    def _consume(self, sku_id: str, quantity_each: int) -> None:
        """Reduce the simulated balance of ``sku_id`` by an allocation."""
        if quantity_each <= 0:
            return
        self._balance[sku_id] = self._balance_of(sku_id) - quantity_each
