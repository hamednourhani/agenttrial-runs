"""Pluggable allocation policies: the policy enum, the scope rule and the book.

One policy per system decides how `place_order` allocates a store PO:
`ALL_OR_NOTHING` reserves it only when a DC can serve it in full,
`SPLIT_ALLOWED` lets it split into a reserved and a backordered child, and
`FEFO_STRICT` reserves it from the earliest-expiring lots. A policy is set
either globally (`GLOBAL`) or for one DC (`DC:<dc_id>`); a DC's own policy
overrides the global one, and a DC without one resolves to the global policy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from b2b_retail.errors import invalid_request
from b2b_retail.master_data import MasterData
from b2b_retail.validation import require_text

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


@dataclass(frozen=True)
class Scope:
    """A parsed policy scope: the global one (`dc_id is None`) or one DC's."""

    text: str
    dc_id: str | None = None


@dataclass(frozen=True)
class PolicySetting:
    """One scope's policy as a caller observes it."""

    scope: str
    policy: str

    def to_dict(self) -> dict[str, Any]:
        return {"scope": self.scope, "policy": self.policy}


def parse_scope(value: Any, field: str = "scope") -> Scope:
    """Validate a scope as `GLOBAL` or `DC:<dc_id>`, returning the parsed scope.

    This is the only scope rule: both policy operations resolve their scope
    through it, so a malformed scope is rejected identically everywhere.
    """
    text = require_text(value, field)
    if text == SCOPE_GLOBAL:
        return Scope(text=text)
    if text.startswith(DC_SCOPE_PREFIX):
        return Scope(
            text=text,
            dc_id=require_text(text[len(DC_SCOPE_PREFIX) :], field),
        )
    raise invalid_request(
        f"{field} must be {SCOPE_GLOBAL} or {DC_SCOPE_PREFIX}<dc_id>."
    )


class AllocationPolicyBook:
    """Owns the global allocation policy and the per-DC overrides; one per system."""

    def __init__(self, master_data: MasterData) -> None:
        self._master_data = master_data
        self._global_policy = DEFAULT_ALLOCATION_POLICY
        self._dc_policies: dict[str, str] = {}

    def set_policy(self, scope_value: Any, policy: str) -> PolicySetting:
        """Store one scope's policy; a DC scope must name a registered DC."""
        scope = parse_scope(scope_value)
        if scope.dc_id is None:
            self._global_policy = policy
        else:
            self._master_data.require_dc(scope.dc_id)
            self._dc_policies[scope.dc_id] = policy
        return PolicySetting(scope=scope.text, policy=policy)

    def get_policy(self, scope_value: Any) -> PolicySetting:
        """Report a scope's effective policy: a DC's own override, else global."""
        scope = parse_scope(scope_value)
        if scope.dc_id is not None:
            self._master_data.require_dc(scope.dc_id)
        return PolicySetting(
            scope=scope.text, policy=self.policy_for_dc(scope.dc_id)
        )

    def policy_for_dc(self, dc_id: str | None) -> str:
        """Return the policy a trade at `dc_id` runs under (None means global).

        The DC's own policy wins when it has one; an unknown DC simply falls
        back to the global policy, leaving the operation that named it to
        reject it through its own lookup.
        """
        if dc_id is None:
            return self._global_policy
        return self._dc_policies.get(dc_id, self._global_policy)
