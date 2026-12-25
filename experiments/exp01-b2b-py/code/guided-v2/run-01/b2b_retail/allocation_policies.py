"""Pluggable allocation policies, scoped globally or to one distribution centre.

An allocation policy tells the unified ``place_order`` entry point how to
consume DC stock for an order:

- ``ALL_OR_NOTHING`` -- reserve every line in full or reject the order.
- ``SPLIT_ALLOWED`` -- reserve what is available now and backorder the rest.
- ``FEFO_STRICT`` -- reserve from expiry-dated lots, earliest expiry first.

Policies are configured per scope: ``"GLOBAL"`` sets the default for every DC,
``"DC:<dc_id>"`` overrides it for one registered DC (otherwise the global
policy applies). This module owns the policy set, the scope parsing rule, the
per-instance policy book and the single scope -> policy resolution rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import DomainError
from .master_data import MasterDataCatalog
from .validation import require_choice, require_non_empty_str, require_non_empty_text

POLICY_ALL_OR_NOTHING = "ALL_OR_NOTHING"
POLICY_SPLIT_ALLOWED = "SPLIT_ALLOWED"
POLICY_FEFO_STRICT = "FEFO_STRICT"

#: Every policy ``set_allocation_policy`` / ``place_order`` may name.
ALLOCATION_POLICIES: tuple[str, ...] = (
    POLICY_ALL_OR_NOTHING,
    POLICY_SPLIT_ALLOWED,
    POLICY_FEFO_STRICT,
)

#: The policy a scope resolves to while nothing was configured for it.
DEFAULT_GLOBAL_POLICY = POLICY_ALL_OR_NOTHING

#: The scope label that configures the default policy of every DC.
GLOBAL_SCOPE = "GLOBAL"
#: The prefix of a scope label configuring one DC's policy.
DC_SCOPE_PREFIX = "DC:"


@dataclass(frozen=True)
class PolicyScope:
    """One validated policy scope: ``GLOBAL`` or ``DC:<dc_id>``."""

    label: str
    dc_id: str | None = None


@dataclass(frozen=True)
class PolicyUpdate:
    """Validated ``set_allocation_policy`` request fields."""

    scope: PolicyScope
    policy: str


@dataclass(frozen=True)
class PolicySetting:
    """The policy one scope currently resolves to."""

    scope: str
    policy: str

    def as_dict(self) -> dict[str, Any]:
        return {"scope": self.scope, "policy": self.policy}


def parse_policy_scope(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> PolicyScope:
    """Validate ``scope`` and, for a DC scope, that the DC is registered."""
    scope = require_non_empty_str(request, "scope")
    if scope == GLOBAL_SCOPE:
        return PolicyScope(label=GLOBAL_SCOPE)
    if scope.startswith(DC_SCOPE_PREFIX):
        dc_id = require_non_empty_text(
            scope[len(DC_SCOPE_PREFIX) :], "scope"
        )
        catalog.get_dc(dc_id)
        return PolicyScope(label=f"{DC_SCOPE_PREFIX}{dc_id}", dc_id=dc_id)
    raise DomainError(
        "VALIDATION",
        f"'scope' must be '{GLOBAL_SCOPE}' or '{DC_SCOPE_PREFIX}<dc_id>'.",
    )


def parse_policy_update(
    catalog: MasterDataCatalog, request: dict[str, Any]
) -> PolicyUpdate:
    """Validate a ``set_allocation_policy`` request against the catalog."""
    return PolicyUpdate(
        scope=parse_policy_scope(catalog, request),
        policy=require_choice(request, "policy", ALLOCATION_POLICIES),
    )


class AllocationPolicyBook:
    """Per-instance policy overrides: one global default plus per-DC policies."""

    def __init__(self) -> None:
        self._global: str = DEFAULT_GLOBAL_POLICY
        self._overrides: dict[str, str] = {}

    def set(self, scope: PolicyScope, policy: str) -> str:
        """Store ``policy`` for ``scope`` and return it."""
        if scope.dc_id is None:
            self._global = policy
        else:
            self._overrides[scope.dc_id] = policy
        return policy

    def policy_for(self, scope: PolicyScope) -> str:
        """Return the policy ``scope`` resolves to (DC override, else global)."""
        return self.policy_for_dc(scope.dc_id)

    def policy_for_dc(self, dc_id: str | None) -> str:
        """Return the policy of ``dc_id``, falling back to the global default."""
        if dc_id is None:
            return self._global
        return self._overrides.get(dc_id, self._global)


class AllocationPolicyService:
    """Reads and writes policy settings through the policy book."""

    def __init__(self, *, book: AllocationPolicyBook) -> None:
        self._book = book

    def set_policy(self, update: PolicyUpdate) -> PolicySetting:
        """Store one scope's policy and report the resulting setting."""
        policy = self._book.set(update.scope, update.policy)
        return PolicySetting(scope=update.scope.label, policy=policy)

    def get_policy(self, scope: PolicyScope) -> PolicySetting:
        """Report the policy one scope resolves to."""
        return PolicySetting(
            scope=scope.label, policy=self._book.policy_for(scope)
        )

    def resolve_for_dc(self, dc_id: str | None) -> str:
        """Return the policy an order routed to ``dc_id`` must be placed under."""
        return self._book.policy_for_dc(dc_id)
