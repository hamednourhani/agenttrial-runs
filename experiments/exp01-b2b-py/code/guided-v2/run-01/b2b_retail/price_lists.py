"""Per-currency supplier price lists and the single pricing authority.

``register_price_list`` sets the per-EACH price of one ``(sku, supplier)`` pair
in one currency. Orders placed by a store whose currency is not ``USD`` are
priced from that store currency's list and converted with the FX rate locked at
order time (see :mod:`b2b_retail.currency`).

``PricingService`` is the one place every order-pricing service asks for a
store's currency, a line's price and a PO's pricing lock; it owns the store
currencies, the FX rates and the price list, so no caller restates those rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .business_clock import BusinessClock
from .currency import (
    BASE_CURRENCY,
    FxRate,
    FxRateBook,
    PoPricing,
    StoreCurrencyBook,
    require_currency_code,
)
from .errors import DomainError
from .master_data import MasterDataCatalog
from .validation import require_int, require_non_empty_str


@dataclass(frozen=True)
class StoreCurrencySetting:
    """The store currency ``set_store_currency`` set, and reports back."""

    store_id: str
    currency: str

    def as_dict(self) -> dict[str, Any]:
        return {"store_id": self.store_id, "currency": self.currency}


def parse_store_currency(request: dict[str, Any]) -> StoreCurrencySetting:
    """Validate the fields of a ``set_store_currency`` request."""
    return StoreCurrencySetting(
        store_id=require_non_empty_str(request, "store_id"),
        currency=require_currency_code(request, "currency"),
    )


@dataclass(frozen=True)
class PriceListEntry:
    """One registered unit price of a ``(sku, supplier)`` pair in one currency."""

    sku_id: str
    supplier_id: str
    currency: str
    unit_price: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "supplier_id": self.supplier_id,
            "currency": self.currency,
            "unit_price": self.unit_price,
        }


def parse_price_list_entry(request: dict[str, Any]) -> PriceListEntry:
    """Validate the field shapes of a ``register_price_list`` request."""
    return PriceListEntry(
        sku_id=require_non_empty_str(request, "sku_id"),
        supplier_id=require_non_empty_str(request, "supplier_id"),
        currency=require_currency_code(request, "currency"),
        unit_price=require_int(request, "unit_price", minimum=0),
    )


class PriceListBook:
    """Per-instance price list, keyed by ``(sku_id, supplier_id, currency)``."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str], PriceListEntry] = {}

    def register(self, entry: PriceListEntry) -> PriceListEntry:
        """Register (or overwrite) the price of one ``(sku, supplier, currency)``."""
        self._entries[(entry.sku_id, entry.supplier_id, entry.currency)] = entry
        return entry

    def price_for(self, sku_id: str, supplier_id: str, currency: str) -> int:
        """Return the registered unit price, rejecting any missing price."""
        unit_price = self.price_or_none(sku_id, supplier_id, currency)
        if unit_price is None:
            raise DomainError(
                "NOT_FOUND",
                f"No price list entry for sku '{sku_id}' from supplier "
                f"'{supplier_id}' in currency '{currency}'.",
            )
        return unit_price

    def price_or_none(
        self, sku_id: str, supplier_id: str, currency: str
    ) -> int | None:
        """Return the registered unit price, or ``None`` when none is registered."""
        entry = self._entries.get((sku_id, supplier_id, currency))
        return None if entry is None else entry.unit_price


class PricingService:
    """Owns store currencies, FX rates and price lists for one system instance."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        currencies: StoreCurrencyBook,
        fx_rates: FxRateBook,
        price_list: PriceListBook,
        clock: BusinessClock,
    ) -> None:
        self._catalog = catalog
        self._currencies = currencies
        self._fx_rates = fx_rates
        self._price_list = price_list
        self._clock = clock

    # -- configuration ---------------------------------------------------

    def set_store_currency(
        self, setting: StoreCurrencySetting
    ) -> StoreCurrencySetting:
        """Set a registered store's trading currency."""
        self._catalog.get_store(setting.store_id)
        self._currencies.set(setting.store_id, setting.currency)
        return setting

    def register_fx_rate(self, rate: FxRate) -> FxRate:
        """Register one FX rate as the newest rate of its currency pair."""
        return self._fx_rates.register(rate)

    def register_price(self, entry: PriceListEntry) -> PriceListEntry:
        """Register one ``(sku, supplier)`` unit price for a registered pair."""
        self._catalog.get_sku(entry.sku_id)
        self._catalog.get_supplier(entry.supplier_id)
        return self._price_list.register(entry)

    # -- pricing lookups -------------------------------------------------

    def currency_for(self, store_id: str) -> str:
        """Return the currency ``store_id`` trades in (``USD`` by default)."""
        return self._currencies.currency(store_id)

    def price_for(self, sku_id: str, supplier_id: str, currency: str) -> int:
        """Return the price list unit price of one ``(sku, supplier)`` pair."""
        return self._price_list.price_for(sku_id, supplier_id, currency)

    def price_or_none(
        self, sku_id: str, supplier_id: str, currency: str
    ) -> int | None:
        """Return the price of one ``(sku, supplier)`` pair, or ``None`` unset."""
        return self._price_list.price_or_none(sku_id, supplier_id, currency)

    def pricing_for(
        self,
        store_id: str,
        original_total_cost: int,
        occurred_at: str | None,
    ) -> PoPricing:
        """Lock the pricing of one order placed by ``store_id``.

        The order's business date -- its ``occurred_at`` when given, else the
        business clock while set -- selects the effective FX rate from the
        store's currency into the base currency. A missing rate rejects the
        order with ``NOT_FOUND``, before any state is touched.
        """
        currency = self.currency_for(store_id)
        rate_ppm = self._fx_rates.rate_for(
            currency,
            BASE_CURRENCY,
            self._clock.date_or_clock(occurred_at),
        )
        return PoPricing(
            currency=currency,
            original_total_cost=original_total_cost,
            fx_rate_ppm=rate_ppm,
        )
