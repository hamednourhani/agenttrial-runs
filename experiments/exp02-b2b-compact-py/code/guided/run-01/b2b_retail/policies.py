"""Allocation policy registry: one global default plus per-DC overrides.

`AllocationPolicyRegistry` is the single owner of the effective policy for a
fulfillment location: a `DC:<dc_id>` override wins, otherwise the global policy
applies (defaulting to `ALL_OR_NOTHING`).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from .contract import ERROR_VALIDATION, DomainError, Handler, Request
from .master_data import MasterData
from .validation import require_choice, require_text

POLICY_ALL_OR_NOTHING = "ALL_OR_NOTHING"
POLICY_SPLIT_ALLOWED = "SPLIT_ALLOWED"
POLICY_FEFO_STRICT = "FEFO_STRICT"
ALLOCATION_POLICIES: tuple[str, ...] = (
    POLICY_ALL_OR_NOTHING,
    POLICY_SPLIT_ALLOWED,
    POLICY_FEFO_STRICT,
)
DEFAULT_ALLOCATION_POLICY = POLICY_ALL_OR_NOTHING

SCOPE_GLOBAL = "GLOBAL"
DC_SCOPE_PREFIX = "DC:"

_SCOPE_KIND_GLOBAL = "GLOBAL"
_SCOPE_KIND_DC = "DC"


@dataclass(frozen=True)
class PolicyScope:
    """A parsed policy scope: either `GLOBAL` or one `DC:<dc_id>`."""

    kind: str
    dc_id: str | None = None

    @property
    def canonical(self) -> str:
        """The canonical scope string (what `set_`/`get_` echo back)."""
        if self.kind == _SCOPE_KIND_GLOBAL:
            return SCOPE_GLOBAL
        return f"{DC_SCOPE_PREFIX}{self.dc_id}"


def parse_policy_scope(raw: Any, field: str = "scope") -> PolicyScope:
    """Parse `GLOBAL` or `DC:<dc_id>`; anything else is a validation failure."""
    text = require_text(raw, field)
    if text == SCOPE_GLOBAL:
        return PolicyScope(kind=_SCOPE_KIND_GLOBAL)
    if text.startswith(DC_SCOPE_PREFIX):
        dc_id = text[len(DC_SCOPE_PREFIX):].strip()
        if dc_id:
            return PolicyScope(kind=_SCOPE_KIND_DC, dc_id=dc_id)
    raise DomainError(
        ERROR_VALIDATION, f"'{field}' must be '{SCOPE_GLOBAL}' or '{DC_SCOPE_PREFIX}<dc_id>'."
    )


class AllocationPolicyRegistry:
    """Single owner of the global allocation policy and per-DC overrides."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._global = DEFAULT_ALLOCATION_POLICY
        self._by_dc: dict[str, str] = {}

    def set_policy(self, *, scope: str, policy: Any) -> dict[str, Any]:
        """Set the global policy or one DC's override; returns the stored pair."""
        parsed = parse_policy_scope(scope)
        validated = require_choice(policy, "policy", ALLOCATION_POLICIES)
        if parsed.kind == _SCOPE_KIND_DC:
            self._master.require_dc(parsed.dc_id)
            self._by_dc[parsed.dc_id] = validated
        else:
            self._global = validated
        return {"scope": parsed.canonical, "policy": validated}

    def get_policy(self, *, scope: str) -> dict[str, Any]:
        """Read the effective policy for `scope` (a DC scope resolves to global)."""
        parsed = parse_policy_scope(scope)
        if parsed.kind == _SCOPE_KIND_DC:
            self._master.require_dc(parsed.dc_id)
            return {"scope": parsed.canonical, "policy": self.resolve(dc_id=parsed.dc_id)}
        return {"scope": parsed.canonical, "policy": self._global}

    def resolve(self, *, dc_id: str | None) -> str:
        """Effective policy for an order at `dc_id`: DC override, else global."""
        if dc_id is not None:
            override = self._by_dc.get(dc_id)
            if override is not None:
                return override
        return self._global

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of the global policy and every per-DC override."""
        return copy.deepcopy({"global": self._global, "by_dc": self._by_dc})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the global policy and the overrides with fresh deep copies."""
        state = copy.deepcopy(snapshot)
        self._global = state["global"]
        self._by_dc = state["by_dc"]


# --- operation handlers ---------------------------------------------------


def _set_allocation_policy(
    registry: AllocationPolicyRegistry, request: Request
) -> dict[str, Any]:
    return registry.set_policy(
        scope=require_text(request.get("scope"), "scope"),
        policy=request.get("policy"),
    )


def _get_allocation_policy(
    registry: AllocationPolicyRegistry, request: Request
) -> dict[str, Any]:
    return registry.get_policy(scope=require_text(request.get("scope"), "scope"))


def handlers(registry: AllocationPolicyRegistry) -> dict[str, Handler]:
    return {
        "set_allocation_policy": lambda request: _set_allocation_policy(registry, request),
        "get_allocation_policy": lambda request: _get_allocation_policy(registry, request),
    }
