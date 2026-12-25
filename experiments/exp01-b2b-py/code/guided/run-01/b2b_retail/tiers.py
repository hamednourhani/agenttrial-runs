"""Store tier policy: the registered tier names and their fair-share weights."""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

from b2b_retail.errors import invalid_request

# Single source of truth for the tier enum: the weight mapping's keys *are* the
# registered tiers, so a tier can never exist without a fair-share weight.
TIER_WEIGHTS: Mapping[str, int] = MappingProxyType(
    {"FLAGSHIP": 3, "STANDARD": 2, "OUTLET": 1}
)

STORE_TIERS: tuple[str, ...] = tuple(TIER_WEIGHTS)


def tier_weight(tier: str) -> int:
    """Return the fair-share weight of a tier, failing on an unknown tier."""
    weight = TIER_WEIGHTS.get(tier)
    if weight is None:
        raise invalid_request(f"tier must be one of: {', '.join(STORE_TIERS)}.")
    return weight
