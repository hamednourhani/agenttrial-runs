"""Money primitives shared by every currency-aware module.

`BASE_CURRENCY` is the one system base currency (credit limits, credit usage,
PO `total_cost`, refunds, and settlement are all denominated in it), and
`to_base` / `convert_costs` are the one FX conversion rule: strict integer
floor division on parts-per-million rates.
"""

from __future__ import annotations

from typing import Any, Mapping

from .contract import ERROR_VALIDATION, DomainError

# The single base currency every amount in the system settles in.
BASE_CURRENCY = "USD"
# Parts per million: `PPM_SCALE` means a rate of 1.0.
PPM_SCALE = 1_000_000


def require_currency(value: Any, field: str) -> str:
    """Accept only a non-empty uppercase currency code string."""
    if type(value) is not str:
        raise DomainError(ERROR_VALIDATION, f"'{field}' must be a currency code string.")
    code = value.strip()
    if not code:
        raise DomainError(
            ERROR_VALIDATION, f"'{field}' must be a non-empty currency code."
        )
    if code != code.upper():
        raise DomainError(
            ERROR_VALIDATION, f"'{field}' must be an uppercase currency code."
        )
    return code


def to_base(amount: int, rate_ppm: int) -> int:
    """Single FX conversion rule: `(amount * rate_ppm) // 1_000_000`."""
    return (amount * rate_ppm) // PPM_SCALE


def convert_costs(costs: Mapping[str, int], rate_ppm: int) -> dict[str, int]:
    """Convert per-bucket original costs into the base currency, total-exact.

    Each bucket is floored on its own (`to_base`); the sub-unit residue between
    the floored parts and the converted total is handed out one unit at a time
    in bucket order, so the converted buckets always sum to
    `to_base(sum(costs.values()), rate_ppm)`.
    """
    converted = {
        bucket: to_base(amount, rate_ppm) for bucket, amount in costs.items()
    }
    residue = to_base(sum(costs.values()), rate_ppm) - sum(converted.values())
    for bucket in converted:
        if residue <= 0:
            break
        converted[bucket] += 1
        residue -= 1
    return converted
