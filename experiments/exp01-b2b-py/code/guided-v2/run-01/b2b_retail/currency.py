"""Base-currency conversion, FX rate registry, store currencies and locked PO pricing.

Every monetary figure that flows through credit limits, credit usage, a purchase
order's ``total_cost``, refunds and settlement is denominated in the system base
currency ``USD``. A store may trade in its own currency (``USD`` until
``set_store_currency``), so every ordered EACH has two prices: the *original*
price in the store's currency, and its *base* equivalent converted at the FX
rate locked when the order was placed.

``PoPricing`` is that lock: it carries the order's ``currency``, its
``original_total_cost`` and the ``fx_rate_ppm`` used, and derives
``base_total_cost`` through the single conversion rule
``(amount * rate_ppm) // 1_000_000``. Because the rate lives on the order, later
FX changes never re-price an existing order or the refund it owes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from .credit import CreditCharge, merge_charges
from .errors import DomainError
from .validation import require_int, require_iso_date, require_non_empty_str

#: The system base currency for credit, PO cost, refunds and settlement.
BASE_CURRENCY = "USD"

#: Parts-per-million scale of every FX rate (``1_000_000`` means ``1.0``).
RATE_SCALE = 1_000_000

#: The identity FX rate: one unit of a currency is one unit of itself.
RATE_ONE = RATE_SCALE


def require_currency_code(request: dict[str, Any], key: str) -> str:
    """Return the request's currency code, a non-empty uppercase string."""
    value = require_non_empty_str(request, key)
    if value != value.strip() or value != value.upper():
        raise DomainError(
            "VALIDATION", f"'{key}' must be an uppercase currency code."
        )
    return value


def convert_amount(amount: int, rate_ppm: int) -> int:
    """Convert ``amount`` by ``rate_ppm`` parts per million, flooring the result."""
    return (amount * rate_ppm) // RATE_SCALE


@dataclass(frozen=True)
class FxRate:
    """One registered exchange rate from ``from_currency`` to ``to_currency``."""

    from_currency: str
    to_currency: str
    rate_ppm: int
    effective_date: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "from_currency": self.from_currency,
            "to_currency": self.to_currency,
            "rate_ppm": self.rate_ppm,
            "effective_date": self.effective_date,
        }


def parse_fx_rate(request: dict[str, Any]) -> FxRate:
    """Validate the fields of a ``set_fx_rate`` request."""
    return FxRate(
        from_currency=require_currency_code(request, "from_currency"),
        to_currency=require_currency_code(request, "to_currency"),
        rate_ppm=require_int(request, "rate_ppm", minimum=1),
        effective_date=require_iso_date(request, "effective_date"),
    )


class FxRateBook:
    """Per-instance FX rate registry: the single effective-rate lookup rule.

    Rates are kept in registration order, so the most recently registered rate
    of a pair wins when two share an effective date (or when no date is being
    resolved against).
    """

    def __init__(self) -> None:
        self._rates: list[FxRate] = []

    def register(self, rate: FxRate) -> FxRate:
        """Record ``rate`` as the most recently registered rate of its pair."""
        self._rates.append(rate)
        return rate

    def rate_for(
        self,
        from_currency: str,
        to_currency: str,
        on_date: str | None = None,
    ) -> int:
        """Return the effective rate from ``from_currency`` to ``to_currency``.

        Converting a currency to itself is always the identity rate. With a
        date, the latest rate of the pair registered on or before that date
        wins (ties go to the most recently registered one); without a date the
        most recently registered rate of the pair wins.
        """
        if from_currency == to_currency:
            return RATE_ONE
        candidates = [
            rate
            for rate in self._rates
            if rate.from_currency == from_currency
            and rate.to_currency == to_currency
        ]
        if on_date is not None:
            eligible = [
                rate for rate in candidates if rate.effective_date <= on_date
            ]
            if eligible:
                return max(
                    enumerate(eligible),
                    key=lambda item: (item[1].effective_date, item[0]),
                )[1].rate_ppm
        elif candidates:
            return candidates[-1].rate_ppm
        raise DomainError(
            "NOT_FOUND",
            f"No effective FX rate from '{from_currency}' to "
            f"'{to_currency}'"
            + (f" on or before '{on_date}'." if on_date is not None else "."),
        )


class StoreCurrencyBook:
    """Per-instance store trading currencies; every store defaults to ``USD``."""

    def __init__(self) -> None:
        self._currencies: dict[str, str] = {}

    def currency(self, store_id: str) -> str:
        """Return ``store_id``'s currency, ``USD`` while it has not been set."""
        return self._currencies.get(store_id, BASE_CURRENCY)

    def set(self, store_id: str, currency: str) -> str:
        """Set ``store_id``'s trading currency and return it."""
        self._currencies[store_id] = currency
        return currency


@dataclass(frozen=True)
class PoPricing:
    """The pricing lock of one purchase order.

    ``base_total_cost`` is always derived from ``original_total_cost`` and
    ``fx_rate_ppm`` through :func:`convert_amount`, so an order's base cost, its
    supplier credit charges and every refund it owes stay consistent with the
    rate it was placed at.
    """

    currency: str = BASE_CURRENCY
    original_total_cost: int = 0
    fx_rate_ppm: int = RATE_ONE

    @property
    def base_currency(self) -> str:
        """Return the system base currency every PO cost is converted into."""
        return BASE_CURRENCY

    @property
    def base_total_cost(self) -> int:
        """Return the order's cost in the base currency."""
        return convert_amount(self.original_total_cost, self.fx_rate_ppm)

    def convert(self, original_amount: int) -> int:
        """Convert one original-currency amount of this order into base currency."""
        return convert_amount(original_amount, self.fx_rate_ppm)

    def with_original_total(self, original_total_cost: int) -> PoPricing:
        """Return a copy re-costed at ``original_total_cost``, rate and currency kept."""
        return replace(self, original_total_cost=original_total_cost)

    def as_dict(self) -> dict[str, Any]:
        """Return the ``get_po_pricing`` payload of this pricing lock."""
        return {
            "currency": self.currency,
            "original_total_cost": self.original_total_cost,
            "base_currency": self.base_currency,
            "base_total_cost": self.base_total_cost,
            "fx_rate_ppm": self.fx_rate_ppm,
        }


def base_charges(
    charges: Sequence[CreditCharge], rate_ppm: int
) -> tuple[CreditCharge, ...]:
    """Convert per-supplier original-currency charges into base currency.

    Each supplier's charge is converted with the one floor-division rule, and
    the rounding residual of the truncated parts is added to the first
    supplier, so the converted charges always sum to
    ``convert_amount(sum(original), rate_ppm)`` — which keeps an amendment's
    refund exactly equal to the drop in the order's base cost.
    """
    original = merge_charges(charges)
    if rate_ppm == RATE_ONE:
        return original
    converted = [
        CreditCharge(
            supplier_id=charge.supplier_id,
            amount=convert_amount(charge.amount, rate_ppm),
        )
        for charge in original
    ]
    if converted:
        residual = convert_amount(
            sum(charge.amount for charge in original), rate_ppm
        ) - sum(charge.amount for charge in converted)
        if residual:
            first = converted[0]
            converted[0] = CreditCharge(
                supplier_id=first.supplier_id, amount=first.amount + residual
            )
    return merge_charges(converted)
