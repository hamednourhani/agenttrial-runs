"""Multi-currency price lists, PPM FX rates and the USD base-currency rule.

Every monetary figure the library settles is expressed in one base currency
(`BASE_CURRENCY`, USD): credit limits, credit usage, a PO's `total_cost`, its
refunds and the settlement summary. A store prices its own orders in its own
currency instead (USD until `set_store_currency` changes it), and each order
locks the rate that converts its original-currency total into the base, so a
later FX move never rewrites what an existing PO charged or refunded.

Rates are registered in parts per million (`PPM_SCALE` is 1.0) and converted
with strict integer floor division. This module owns both the books behind the
currency operations and the single conversion/pricing arithmetic every order
path shares.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from b2b_retail.errors import fx_rate_not_found, missing_price
from b2b_retail.master_data import MasterData

BASE_CURRENCY = "USD"
PPM_SCALE = 1_000_000
# The rate of a currency against itself: 1.0 expressed in parts per million.
IDENTITY_RATE_PPM = PPM_SCALE

PriceKey = tuple[str, str]


def convert_to_base(amount: int, rate_ppm: int) -> int:
    """Convert an original-currency amount into the base currency at `rate_ppm`.

    Strict integer floor division, and the only conversion arithmetic in the
    library, so every total, charge and refund is converted identically.
    """
    return (amount * rate_ppm) // PPM_SCALE


@dataclass(frozen=True)
class StoreCurrency:
    """One store's order currency."""

    store_id: str
    currency: str

    def to_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "currency": self.currency}


@dataclass(frozen=True)
class FxRate:
    """One registered rate, with the registration order that breaks ties.

    `sequence` is the order the rate was registered in: it decides which rate
    wins when two share an `effective_date` (and is the whole selection rule
    when no date is available), and stays out of `to_dict`, whose shape is the
    serialized contract.
    """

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


@dataclass(frozen=True)
class PriceListEntry:
    """One registered unit price for a `(sku, supplier, currency)` triple."""

    sku_id: str
    supplier_id: str
    currency: str
    unit_price: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "currency": self.currency,
            "unit_price": self.unit_price,
        }


@dataclass(frozen=True)
class PoMoney:
    """The money contract a PO is priced under: its currency and locked rate.

    `currency` is the store currency the PO's original amount is expressed in,
    and `fx_rate_ppm` the `currency -> USD` rate locked when the PO was raised.
    """

    currency: str = BASE_CURRENCY
    fx_rate_ppm: int = IDENTITY_RATE_PPM

    def base_amount(self, original_amount: int) -> int:
        """Convert an amount in the PO's own currency into base USD."""
        return convert_to_base(original_amount, self.fx_rate_ppm)


class StoreCurrencyBook:
    """Owns each store's order currency; one instance per system."""

    def __init__(self) -> None:
        self._currencies: dict[str, str] = {}

    def set(self, store_id: str, currency: str) -> StoreCurrency:
        """Price `store_id`'s future orders in `currency` and return the choice."""
        self._currencies[store_id] = currency
        return StoreCurrency(store_id=store_id, currency=currency)

    def currency_of(self, store_id: str) -> str:
        """Return a store's order currency, `BASE_CURRENCY` until it is set."""
        return self._currencies.get(store_id, BASE_CURRENCY)


class FxRateBook:
    """Owns every registered FX rate and the effective-rate rule; one per system."""

    def __init__(self) -> None:
        self._rates: list[FxRate] = []

    def add(
        self,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> FxRate:
        """Register one rate, exactly as given, and return it."""
        rate = FxRate(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
            sequence=len(self._rates) + 1,
        )
        self._rates.append(rate)
        return rate

    def effective_rate(
        self, from_currency: str, to_currency: str, as_of_date: str | None
    ) -> int | None:
        """Return the PPM rate in force for a pair, or None when none applies.

        A currency is always worth exactly 1.0 of itself. Otherwise the latest
        registered rate effective on or before `as_of_date` wins (ties on the
        same date going to the most recent registration); with no date at all,
        the most recently registered rate of the pair is the one in force.
        """
        if from_currency == to_currency:
            return IDENTITY_RATE_PPM
        registered = [
            rate
            for rate in self._rates
            if (rate.from_currency, rate.to_currency)
            == (from_currency, to_currency)
        ]
        if as_of_date is None:
            if not registered:
                return None
            return max(registered, key=lambda rate: rate.sequence).rate_ppm
        effective = [
            rate for rate in registered if rate.effective_date <= as_of_date
        ]
        if not effective:
            return None
        return max(
            effective, key=lambda rate: (rate.effective_date, rate.sequence)
        ).rate_ppm


class PriceListBook:
    """Owns every registered unit price; one instance per system."""

    def __init__(self) -> None:
        self._prices: dict[tuple[str, str, str], int] = {}

    def set(
        self,
        sku_id: str,
        supplier_id: str,
        currency: str,
        unit_price: int,
    ) -> PriceListEntry:
        """Set (overwriting any earlier entry) one triple's unit price."""
        self._prices[(sku_id, supplier_id, currency)] = unit_price
        return PriceListEntry(
            sku_id=sku_id,
            supplier_id=supplier_id,
            currency=currency,
            unit_price=unit_price,
        )

    def price_for(
        self, sku_id: str, supplier_id: str, currency: str
    ) -> int | None:
        """Return a triple's registered unit price, or None when it has none."""
        return self._prices.get((sku_id, supplier_id, currency))


class CurrencyService:
    """Owns the currency operations and the pricing rules orders build on."""

    def __init__(
        self,
        master_data: MasterData,
        rates: FxRateBook,
        store_currencies: StoreCurrencyBook,
        prices: PriceListBook,
    ) -> None:
        self._master_data = master_data
        self._rates = rates
        self._store_currencies = store_currencies
        self._prices = prices

    # -- administrative operations -----------------------------------------
    def set_store_currency(self, store_id: str, currency: str) -> StoreCurrency:
        """Price one registered store's future orders in `currency`."""
        store = self._master_data.require_store(store_id)
        return self._store_currencies.set(store.store_id, currency)

    def set_fx_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> FxRate:
        """Register one `from_currency -> to_currency` rate from `effective_date`."""
        return self._rates.add(
            from_currency, to_currency, rate_ppm, effective_date
        )

    def register_price_list(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        currency: str,
        unit_price: int,
    ) -> PriceListEntry:
        """Register one `(sku, supplier, currency)` unit price, overwriting."""
        sku = self._master_data.require_sku(sku_id)
        supplier = self._master_data.require_supplier(supplier_id)
        return self._prices.set(
            sku.sku_id, supplier.supplier_id, currency, unit_price
        )

    # -- rules every order path shares -------------------------------------
    def money_for(self, store_id: str, as_of_date: str | None) -> PoMoney:
        """Lock one store's currency and the rate converting it into base USD.

        This is the only place an order resolves its store currency and FX
        rate, and the only place a non-USD store with no effective rate to USD
        is rejected (`NOT_FOUND`), before any state changes.
        """
        currency = self._store_currencies.currency_of(store_id)
        rate_ppm = self._rates.effective_rate(
            currency, BASE_CURRENCY, as_of_date
        )
        if rate_ppm is None:
            raise fx_rate_not_found(currency, BASE_CURRENCY, as_of_date)
        return PoMoney(currency=currency, fx_rate_ppm=rate_ppm)

    def base_unit_price(self, sku_id: str, supplier_id: str) -> int | None:
        """Return a `(sku, supplier)` price list entry in the base currency, if any.

        A supplier with no base-currency entry has no comparable price, which is
        what the replenishment supplier ranking weights last.
        """
        return self._prices.price_for(sku_id, supplier_id, BASE_CURRENCY)

    def unit_prices(
        self,
        keys: Iterable[PriceKey],
        *,
        currency: str,
        explicit_unit_price: int | None,
    ) -> dict[PriceKey, int]:
        """Resolve one unit price per `(sku_id, supplier_id)` key.

        An explicit request price wins for every key; otherwise each key must
        carry a price list entry in the store's currency, and a missing one
        rejects the whole request (`NOT_FOUND`) before anything is written.
        """
        pairs = tuple(dict.fromkeys(keys))
        if explicit_unit_price is not None:
            return {key: explicit_unit_price for key in pairs}
        prices: dict[PriceKey, int] = {}
        for sku_id, supplier_id in pairs:
            price = self._prices.price_for(sku_id, supplier_id, currency)
            if price is None:
                raise missing_price(sku_id, supplier_id, currency)
            prices[(sku_id, supplier_id)] = price
        return prices
