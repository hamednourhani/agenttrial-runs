"""Multi-currency pricing: store currencies, FX rates, price lists, and quotes.

`PricingService` is the single owner of every money-conversion rule: the
system base currency (`USD`), parts-per-million FX conversion, the effective
rate lookup for a request's business date, and per-supplier base-currency cost
allocation. Order-owning modules (`replenishment`, `lots`, `vmi`) ask it for a
quote and never do currency arithmetic themselves.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Mapping

from .contract import (
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .dates import require_iso_date
from .ledger import MovementScope
from .master_data import MasterData
from .validation import (
    require_non_negative_int,
    require_positive_int,
    require_text,
)

# The one base currency for credit, cost, refunds, and settlement.
BASE_CURRENCY = "USD"
# FX rates are stored in parts per million (`1_000_000` == `1.0`).
PPM_SCALE = 1_000_000


def require_currency(value: Any, field: str) -> str:
    """Accept only a non-empty uppercase currency code string."""
    text = require_text(value, field)
    if text != text.upper():
        raise DomainError(
            ERROR_VALIDATION, f"'{field}' must be an uppercase currency code."
        )
    return text


def base_amount(amount: int, rate_ppm: int) -> int:
    """Single FX conversion rule: strict integer floor division in ppm."""
    return (amount * rate_ppm) // PPM_SCALE


def allocate_base_costs(
    original_costs: Mapping[str, int], rate_ppm: int
) -> dict[str, int]:
    """Convert per-supplier original costs so they sum to the converted total.

    Each bucket's exact share is floored, then the leftover units (fewer than
    the number of buckets) go to the largest fractional remainders, breaking
    ties by supplier id. With one supplier this is exactly `base_amount`.
    """
    base_total = base_amount(sum(original_costs.values()), rate_ppm)
    shares: dict[str, int] = {}
    remainders: list[tuple[int, str]] = []
    for supplier_id, amount in original_costs.items():
        scaled = amount * rate_ppm
        shares[supplier_id] = scaled // PPM_SCALE
        remainders.append((scaled % PPM_SCALE, supplier_id))
    leftover = base_total - sum(shares.values())
    remainders.sort(key=lambda item: (-item[0], item[1]))
    for index in range(leftover):
        _, supplier_id = remainders[index % len(remainders)]
        shares[supplier_id] += 1
    return shares


@dataclass(frozen=True)
class OrderQuote:
    """A priced order in both its original currency and the `USD` base currency."""

    currency: str
    fx_rate_ppm: int
    original_total_cost: int
    base_total_cost: int
    original_costs: Mapping[str, int]
    base_costs: Mapping[str, int]


def build_quote(
    *, currency: str, rate_ppm: int, original_costs: Mapping[str, int]
) -> OrderQuote:
    """The single quote formula: original per-supplier costs plus FX conversion."""
    costs = dict(original_costs)
    original_total = sum(costs.values())
    return OrderQuote(
        currency=currency,
        fx_rate_ppm=rate_ppm,
        original_total_cost=original_total,
        base_total_cost=base_amount(original_total, rate_ppm),
        original_costs=MappingProxyType(costs),
        base_costs=MappingProxyType(allocate_base_costs(costs, rate_ppm)),
    )


@dataclass(frozen=True)
class FxRate:
    """One registered exchange rate with its registration sequence."""

    from_currency: str
    to_currency: str
    rate_ppm: int
    effective_date: str
    sequence: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_currency": self.from_currency,
            "to_currency": self.to_currency,
            "rate_ppm": self.rate_ppm,
            "effective_date": self.effective_date,
        }


class FxRegistry:
    """Registered FX rates, resolved by effective date and registration order."""

    def __init__(self) -> None:
        self._rates: dict[tuple[str, str], list[FxRate]] = {}
        self._sequence = 0

    def register(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> FxRate:
        self._sequence += 1
        rate = FxRate(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
            sequence=self._sequence,
        )
        self._rates.setdefault((from_currency, to_currency), []).append(rate)
        return rate

    def rate_for(
        self, from_currency: str, to_currency: str, on_date: str | None
    ) -> int:
        """Effective rate: same currency is `1_000_000`; else latest applicable."""
        if from_currency == to_currency:
            return PPM_SCALE
        rates = self._rates.get((from_currency, to_currency), [])
        if on_date is None:
            if not rates:
                raise _missing_rate(from_currency, to_currency)
            return max(rates, key=lambda rate: rate.sequence).rate_ppm
        eligible = [rate for rate in rates if rate.effective_date <= on_date]
        if not eligible:
            raise _missing_rate(from_currency, to_currency)
        return max(
            eligible, key=lambda rate: (rate.effective_date, rate.sequence)
        ).rate_ppm


def _missing_rate(from_currency: str, to_currency: str) -> DomainError:
    return DomainError(
        ERROR_NOT_FOUND,
        f"No effective FX rate from '{from_currency}' to '{to_currency}'.",
    )


class StoreCurrencies:
    """Per-store currency codes, defaulting every store to `USD`."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._currencies: dict[str, str] = {}

    def set_currency(self, store_id: str, currency: str) -> str:
        self._master.require_store(store_id)
        self._currencies[store_id] = currency
        return currency

    def currency_for(self, store_id: str) -> str:
        self._master.require_store(store_id)
        return self._currencies.get(store_id, BASE_CURRENCY)


class PriceListRegistry:
    """Per-`(sku_id, supplier_id, currency)` unit prices, overwritten on re-register."""

    def __init__(self, *, master_data: MasterData) -> None:
        self._master = master_data
        self._prices: dict[tuple[str, str, str], int] = {}

    def register(
        self, *, sku_id: str, supplier_id: str, currency: str, unit_price: int
    ) -> None:
        self._master.require_sku(sku_id)
        self._master.require_supplier(supplier_id)
        self._prices[(sku_id, supplier_id, currency)] = unit_price

    def price_for(self, sku_id: str, supplier_id: str, currency: str) -> int | None:
        return self._prices.get((sku_id, supplier_id, currency))


class PricingService:
    """Currency, FX, and price-list registration plus order quoting."""

    def __init__(
        self,
        *,
        scope: MovementScope,
        currencies: StoreCurrencies,
        fx: FxRegistry,
        price_lists: PriceListRegistry,
    ) -> None:
        self._scope = scope
        self._currencies = currencies
        self._fx = fx
        self._price_lists = price_lists

    # --- lookups ----------------------------------------------------------

    def store_currency(self, store_id: str) -> str:
        return self._currencies.currency_for(store_id)

    def current_date(self) -> str | None:
        """Request `occurred_at`, else the business clock, else `None`."""
        return self._scope.occurred_at()

    def resolve_unit_price(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        store_id: str,
        explicit_unit_price: int | None,
    ) -> int:
        """Explicit price wins; otherwise the store-currency price list entry."""
        if explicit_unit_price is not None:
            return explicit_unit_price
        currency = self.store_currency(store_id)
        price = self._price_lists.price_for(sku_id, supplier_id, currency)
        if price is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No price list entry for SKU '{sku_id}', supplier "
                f"'{supplier_id}', currency '{currency}'.",
            )
        return price

    def quote(
        self, *, store_id: str, original_costs: Mapping[str, int]
    ) -> OrderQuote:
        """Price `original_costs` in the store currency and convert to `USD`."""
        currency = self.store_currency(store_id)
        rate_ppm = self._fx.rate_for(currency, BASE_CURRENCY, self.current_date())
        return build_quote(
            currency=currency, rate_ppm=rate_ppm, original_costs=original_costs
        )

    def quote_locked(
        self,
        *,
        currency: str,
        rate_ppm: int,
        original_costs: Mapping[str, int],
    ) -> OrderQuote:
        """Re-quote lines at an already-locked PO currency and FX rate."""
        return build_quote(
            currency=currency, rate_ppm=rate_ppm, original_costs=original_costs
        )

    # --- operations -------------------------------------------------------

    def set_store_currency(self, *, store_id: str, currency: str) -> dict[str, Any]:
        self._currencies.set_currency(store_id, currency)
        return {"store_id": store_id, "currency": currency}

    def set_fx_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> dict[str, Any]:
        rate = self._fx.register(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
        )
        return rate.to_dict()

    def register_price_list(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        currency: str,
        unit_price: int,
    ) -> dict[str, Any]:
        self._price_lists.register(
            sku_id=sku_id,
            supplier_id=supplier_id,
            currency=currency,
            unit_price=unit_price,
        )
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "currency": currency,
            "unit_price": unit_price,
        }


# --- operation handlers ---------------------------------------------------


def _set_store_currency(service: PricingService, request: Request) -> dict[str, Any]:
    return service.set_store_currency(
        store_id=require_text(request.get("store_id"), "store_id"),
        currency=require_currency(request.get("currency"), "currency"),
    )


def _set_fx_rate(service: PricingService, request: Request) -> dict[str, Any]:
    return service.set_fx_rate(
        from_currency=require_currency(
            request.get("from_currency"), "from_currency"
        ),
        to_currency=require_currency(request.get("to_currency"), "to_currency"),
        rate_ppm=require_positive_int(request.get("rate_ppm"), "rate_ppm"),
        effective_date=require_iso_date(
            request.get("effective_date"), "effective_date"
        ),
    )


def _register_price_list(service: PricingService, request: Request) -> dict[str, Any]:
    return service.register_price_list(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        currency=require_currency(request.get("currency"), "currency"),
        unit_price=require_non_negative_int(
            request.get("unit_price"), "unit_price"
        ),
    )


def handlers(service: PricingService) -> dict[str, Handler]:
    return {
        "set_store_currency": lambda request: _set_store_currency(service, request),
        "set_fx_rate": lambda request: _set_fx_rate(service, request),
        "register_price_list": lambda request: _register_price_list(
            service, request
        ),
    }
