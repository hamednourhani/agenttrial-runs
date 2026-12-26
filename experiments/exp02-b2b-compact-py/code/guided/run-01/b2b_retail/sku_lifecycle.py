"""SKU discontinuation lifecycle and substitute-SKU rules.

`SkuLifecycleRegistry` is the single owner of SKU orderability (a SKU is
`ACTIVE` until it is discontinued, optionally pointing at a replacement) and of
each SKU's ordered substitute priority list. `SkuSubstitutionService` reports
the substitute-inclusive available-to-promise view built from those rules.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Sequence

from .contract import (
    ERROR_INVALID_STATE,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .ledger import StockLedger, dc_available_bucket
from .master_data import MasterData
from .reconciliation import FreezeRegistry
from .validation import (
    optional_text,
    require_list,
    require_mapping,
    require_positive_int,
    require_text,
)

SKU_STATUS_DISCONTINUED = "DISCONTINUED"


@dataclass(frozen=True)
class Substitute:
    """One substitute SKU: `ratio` of its EACH fulfill one original EACH."""

    sku_id: str
    ratio: int

    def to_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "ratio": self.ratio}


@dataclass(frozen=True)
class Substitution:
    """One substitution actually reserved on a purchase order."""

    original_sku_id: str
    substitute_sku_id: str
    original_equiv_each: int
    substitute_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_sku_id": self.original_sku_id,
            "substitute_sku_id": self.substitute_sku_id,
            "original_equiv_each": self.original_equiv_each,
            "substitute_each": self.substitute_each,
        }


def substitute_take_equiv(
    *,
    shortage_equiv: int,
    ratio: int,
    available_each: int,
    order_multiple_each: int,
) -> int:
    """Single rule for how many original-equivalent units a substitute covers.

    The substitute can supply `available_each // ratio` equivalent units, capped
    by the remaining shortage, and the taken substitute quantity
    (`take_equiv * ratio`) must be a whole multiple of the substitute's order
    multiple, so `take_equiv` is floored to `order_multiple / gcd(ratio, m)`.
    """
    if shortage_equiv <= 0 or ratio <= 0 or available_each <= 0:
        return 0
    max_equiv = min(shortage_equiv, available_each // ratio)
    step = order_multiple_each // math.gcd(ratio, order_multiple_each)
    return (max_equiv // step) * step


class SkuLifecycleRegistry:
    """SKU discontinuation state plus each SKU's ordered substitute list."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._discontinued: dict[str, str | None] = {}
        self._substitutes: dict[str, tuple[Substitute, ...]] = {}

    # --- discontinuation --------------------------------------------------

    def is_discontinued(self, sku_id: str) -> bool:
        """Whether `sku_id` has been marked `DISCONTINUED`."""
        return sku_id in self._discontinued

    def require_orderable(self, sku_ids: Sequence[str]) -> None:
        """Single guard: reject new orders/POs referencing a discontinued SKU."""
        for sku_id in sku_ids:
            if self.is_discontinued(sku_id):
                raise DomainError(
                    ERROR_INVALID_STATE,
                    f"SKU '{sku_id}' is {SKU_STATUS_DISCONTINUED} and cannot be ordered.",
                )

    def discontinue_sku(
        self, *, sku_id: str, replacement_sku_id: str | None = None
    ) -> dict[str, Any]:
        """Mark a registered, still-active SKU as `DISCONTINUED`."""
        self._master.require_sku(sku_id)
        if self.is_discontinued(sku_id):
            raise DomainError(
                ERROR_INVALID_STATE,
                f"SKU '{sku_id}' is already {SKU_STATUS_DISCONTINUED}.",
            )
        if replacement_sku_id is not None:
            self._require_replacement(sku_id, replacement_sku_id)
        self._discontinued[sku_id] = replacement_sku_id
        return {
            "sku_id": sku_id,
            "status": SKU_STATUS_DISCONTINUED,
            "replacement_sku_id": replacement_sku_id,
        }

    def _require_replacement(self, sku_id: str, replacement_sku_id: str) -> None:
        if replacement_sku_id == sku_id:
            raise DomainError(
                ERROR_VALIDATION,
                f"SKU '{sku_id}' cannot be its own replacement.",
            )
        self._master.require_sku(replacement_sku_id)
        if self.is_discontinued(replacement_sku_id):
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Replacement SKU '{replacement_sku_id}' is "
                f"{SKU_STATUS_DISCONTINUED}.",
            )

    # --- substitution rules -----------------------------------------------

    def substitutes_for(self, sku_id: str) -> tuple[Substitute, ...]:
        """The ordered substitute priority list configured for `sku_id`."""
        return self._substitutes.get(sku_id, ())

    def set_substitution(
        self, *, sku_id: str, substitutes: Sequence[Substitute]
    ) -> dict[str, Any]:
        """Replace the ordered substitute priority list of one SKU."""
        self._master.require_sku(sku_id)
        self._require_substitutes(sku_id, substitutes)
        self._substitutes[sku_id] = tuple(substitutes)
        return {
            "sku_id": sku_id,
            "substitutes": [substitute.to_dict() for substitute in substitutes],
        }

    def _require_substitutes(
        self, sku_id: str, substitutes: Sequence[Substitute]
    ) -> None:
        if not substitutes:
            raise DomainError(ERROR_VALIDATION, "'substitutes' must not be empty.")
        seen: set[str] = set()
        for substitute in substitutes:
            if substitute.sku_id == sku_id:
                raise DomainError(
                    ERROR_VALIDATION,
                    f"SKU '{sku_id}' cannot substitute for itself.",
                )
            if substitute.sku_id in seen:
                raise DomainError(
                    ERROR_VALIDATION,
                    f"Substitute SKU '{substitute.sku_id}' is listed more than once.",
                )
            seen.add(substitute.sku_id)
            self._master.require_sku(substitute.sku_id)
            if self.is_discontinued(substitute.sku_id):
                raise DomainError(
                    ERROR_INVALID_STATE,
                    f"Substitute SKU '{substitute.sku_id}' is "
                    f"{SKU_STATUS_DISCONTINUED}.",
                )

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of SKU discontinuation state and substitute rules."""
        return copy.deepcopy(
            {
                "discontinued": self._discontinued,
                "substitutes": self._substitutes,
            }
        )

    def restore_state(self, snapshot: Any) -> None:
        """Replace both lifecycle registries with a fresh deep copy."""
        state = copy.deepcopy(snapshot)
        self._discontinued = state["discontinued"]
        self._substitutes = state["substitutes"]


class SkuSubstitutionService:
    """Substitute-inclusive available-to-promise view for one DC SKU."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        lifecycle: SkuLifecycleRegistry,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._lifecycle = lifecycle

    def get_substitutable_atp(self, *, dc_id: str, sku_id: str) -> dict[str, Any]:
        """Direct available plus the substitute-equivalent availability at a DC."""
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        direct_available_each = (
            self._available_each(dc_id, sku.sku_id)
            if self._is_usable(dc_id, sku.sku_id)
            else 0
        )
        substitute_equiv_each = sum(
            self._available_each(dc_id, substitute.sku_id) // substitute.ratio
            for substitute in self._lifecycle.substitutes_for(sku.sku_id)
            if self._is_usable(dc_id, substitute.sku_id)
        )
        return {
            "dc_id": dc_id,
            "sku_id": sku.sku_id,
            "direct_available_each": direct_available_each,
            "substitute_available_equiv_each": substitute_equiv_each,
            "total_available_equiv_each": direct_available_each + substitute_equiv_each,
        }

    def _is_usable(self, dc_id: str, sku_id: str) -> bool:
        """A SKU contributes to substitutable ATP only when it can be ordered here."""
        if self._lifecycle.is_discontinued(sku_id):
            return False
        return not self._freezes.is_frozen(dc_id, sku_id)

    def _available_each(self, dc_id: str, sku_id: str) -> int:
        return self._ledger.balance(dc_available_bucket(dc_id), sku_id)


# --- operation handlers ---------------------------------------------------


def parse_substitutes(raw: Any) -> list[Substitute]:
    """Parse an ordered `substitutes` array into validated substitute rules."""
    entries = require_list(raw, "substitutes")
    substitutes: list[Substitute] = []
    for index, entry in enumerate(entries):
        rule = require_mapping(entry, f"substitutes[{index}]")
        substitutes.append(
            Substitute(
                sku_id=require_text(rule.get("sku_id"), f"substitutes[{index}].sku_id"),
                ratio=require_positive_int(rule.get("ratio"), f"substitutes[{index}].ratio"),
            )
        )
    return substitutes


def _discontinue_sku(
    service: SkuLifecycleRegistry, request: Request
) -> dict[str, Any]:
    return service.discontinue_sku(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        replacement_sku_id=optional_text(request, "replacement_sku_id"),
    )


def _set_substitution(
    service: SkuLifecycleRegistry, request: Request
) -> dict[str, Any]:
    return service.set_substitution(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        substitutes=parse_substitutes(request.get("substitutes")),
    )


def _get_substitutable_atp(
    service: SkuSubstitutionService, request: Request
) -> dict[str, Any]:
    return service.get_substitutable_atp(
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def handlers(
    lifecycle: SkuLifecycleRegistry, service: SkuSubstitutionService
) -> dict[str, Handler]:
    return {
        "discontinue_sku": lambda request: _discontinue_sku(lifecycle, request),
        "set_substitution": lambda request: _set_substitution(lifecycle, request),
        "get_substitutable_atp": lambda request: _get_substitutable_atp(service, request),
    }
