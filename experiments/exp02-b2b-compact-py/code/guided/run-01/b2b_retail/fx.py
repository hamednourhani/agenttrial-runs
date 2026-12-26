"""Store currencies, FX rates, price lists, and the single order-pricing rule.

`CurrencyService` owns the three currency/pricing operations (`set_store_currency`,
`set_fx_rate`, `register_price_list`) and the two pricing rules every order path
shares: `quote` (a store's currency plus its effective rate to the base currency
at the request's business date) and `unit_price` (an explicit unit price, else
the registered price list for the store's currency).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .contract import ERROR_NOT_FOUND, DomainError, Handler, Request
from .dates import require_iso_date
from .master_data import MasterData
from .money import (
    BASE_CURRENCY,
    PPM_SCALE,
    convert_costs,
    require_currency,
    to_base,
)
from .validation import require_non_negative_int, require_positive_int, require_text


@dataclass(frozen=True)
class FxRate:
    """One registered FX rate, in force from `effective_date` onwards."""

    from_currency: str
    to_currency: str
    rate_ppm: int
    effective_date: str
    # Registration order: the newest registration wins a same-date tie.
    sequence: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_currency": self.from_currency,
            "to_currency": self.to_currency,
            "rate_ppm": self.rate_ppm,
            "effective_date": self.effective_date,
        }


@dataclass(frozen=True)
class FxQuote:
    """An order's locked store currency and its effective rate to the base currency."""

    currency: str
    rate_ppm: int

    def base(self, amount: int) -> int:
        """Convert an original-currency amount at this locked rate."""
        return to_base(amount, self.rate_ppm)

    def base_costs(self, costs: Mapping[str, int]) -> dict[str, int]:
        """Convert per-bucket original costs at this locked rate, keeping the total exact."""
        return convert_costs(costs, self.rate_ppm)


@dataclass(frozen=True)
class PriceEntry:
    """The unit price of one `(sku_id, supplier_id, currency)` price list entry."""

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


class FxRegistry:
    """Registered FX rates per currency pair, resolved by business date."""

    def __init__(self) -> None:
        self._rates: dict[tuple[str, str], list[FxRate]] = {}
        self._registered = 0

    def set_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> FxRate:
        """Register one rate; a later registration supersedes on the same date."""
        self._registered += 1
        rate = FxRate(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
            sequence=self._registered,
        )
        self._rates.setdefault((from_currency, to_currency), []).append(rate)
        return rate

    def rate_for(
        self, from_currency: str, to_currency: str, *, as_of_date: str | None
    ) -> int | None:
        """Effective rate for the pair, or `None` when no rate is in force.

        The same currency is always `1.0`. With a date, the latest rate whose
        `effective_date <= as_of_date` wins (newest registration breaks ties);
        without a date, the most recently registered rate wins.
        """
        if from_currency == to_currency:
            return PPM_SCALE
        candidates = self._rates.get((from_currency, to_currency), [])
        if as_of_date is None:
            if not candidates:
                return None
            return max(candidates, key=lambda rate: rate.sequence).rate_ppm
        in_force = [rate for rate in candidates if rate.effective_date <= as_of_date]
        if not in_force:
            return None
        return max(
            in_force, key=lambda rate: (rate.effective_date, rate.sequence)
        ).rate_ppm

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every registered rate and the registration counter."""
        return copy.deepcopy({"rates": self._rates, "registered": self._registered})

    def restore_state(self, snapshot: Any) -> None:
        """Replace every registered rate with a fresh deep copy of `snapshot`."""
        state = copy.deepcopy(snapshot)
        self._rates = state["rates"]
        self._registered = state["registered"]


class PriceRegistry:
    """Unit prices per `(sku_id, supplier_id, currency)`, overwritten on re-set."""

    def __init__(self) -> None:
        self._prices: dict[tuple[str, str, str], PriceEntry] = {}

    def set_price(
        self, *, sku_id: str, supplier_id: str, currency: str, unit_price: int
    ) -> PriceEntry:
        entry = PriceEntry(
            sku_id=sku_id,
            supplier_id=supplier_id,
            currency=currency,
            unit_price=unit_price,
        )
        self._prices[(sku_id, supplier_id, currency)] = entry
        return entry

    def price_for(self, sku_id: str, supplier_id: str, currency: str) -> int | None:
        """The registered unit price, or `None` when the triple has no entry."""
        entry = self._prices.get((sku_id, supplier_id, currency))
        return None if entry is None else entry.unit_price

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every registered price-list entry."""
        return copy.deepcopy({"prices": self._prices})

    def restore_state(self, snapshot: Any) -> None:
        """Replace every price-list entry with a fresh deep copy of `snapshot`."""
        self._prices = copy.deepcopy(snapshot["prices"])


class CurrencyService:
    """Store currencies, FX rates, price lists, and the one order-pricing rule."""

    def __init__(
        self, *, master_data: MasterData, request_date: Callable[[], str | None]
    ) -> None:
        self._master = master_data
        self._request_date = request_date
        self._rates = FxRegistry()
        self._prices = PriceRegistry()

    # --- operations -------------------------------------------------------

    def set_store_currency(self, *, store_id: str, currency: str) -> dict[str, Any]:
        """Set (or re-set) a registered store's ordering currency."""
        store = self._master.set_store_currency(store_id, currency)
        return {"store_id": store.store_id, "currency": store.currency}

    def set_fx_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> dict[str, Any]:
        """Register one parts-per-million exchange rate."""
        return self._rates.set_rate(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
        ).to_dict()

    def register_price_list(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        currency: str,
        unit_price: int,
    ) -> dict[str, Any]:
        """Set the unit price of one `(sku_id, supplier_id, currency)` triple."""
        self._master.require_sku(sku_id)
        self._master.require_supplier(supplier_id)
        return self._prices.set_price(
            sku_id=sku_id,
            supplier_id=supplier_id,
            currency=currency,
            unit_price=unit_price,
        ).to_dict()

    # --- order pricing rules ----------------------------------------------

    def quote(self, store_id: str) -> FxQuote:
        """The store's order-time currency plus its effective rate to the base currency.

        A store with no effective `(currency, base)` rate cannot be priced, so
        the whole order is rejected as `NOT_FOUND` before any state changes.
        """
        currency = self._master.require_store(store_id).currency
        rate_ppm = self._rates.rate_for(
            currency, BASE_CURRENCY, as_of_date=self._request_date()
        )
        if rate_ppm is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No effective FX rate from '{currency}' to '{BASE_CURRENCY}'.",
            )
        return FxQuote(currency=currency, rate_ppm=rate_ppm)

    def price_list_price(
        self, *, sku_id: str, supplier_id: str, currency: str
    ) -> int | None:
        """The registered price-list unit price, or `None` when none exists."""
        return self._prices.price_for(sku_id, supplier_id, currency)

    def unit_price(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        currency: str,
        explicit: int | None,
    ) -> int:
        """Single price rule: an explicit unit price wins, else the price list."""
        if explicit is not None:
            return explicit
        price = self._prices.price_for(sku_id, supplier_id, currency)
        if price is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No price list entry for SKU '{sku_id}' from supplier "
                f"'{supplier_id}' in currency '{currency}'.",
            )
        return price

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of the FX-rate and price-list registries."""
        return {
            "rates": self._rates.snapshot_state(),
            "prices": self._prices.snapshot_state(),
        }

    def restore_state(self, snapshot: Any) -> None:
        """Restore both registries with fresh deep copies of `snapshot`."""
        self._rates.restore_state(snapshot["rates"])
        self._prices.restore_state(snapshot["prices"])


# --- operation handlers ---------------------------------------------------


def _set_store_currency(service: CurrencyService, request: Request) -> dict[str, Any]:
    return service.set_store_currency(
        store_id=require_text(request.get("store_id"), "store_id"),
        currency=require_currency(request.get("currency"), "currency"),
    )


def _set_fx_rate(service: CurrencyService, request: Request) -> dict[str, Any]:
    return service.set_fx_rate(
        from_currency=require_currency(request.get("from_currency"), "from_currency"),
        to_currency=require_currency(request.get("to_currency"), "to_currency"),
        rate_ppm=require_positive_int(request.get("rate_ppm"), "rate_ppm"),
        effective_date=require_iso_date(request.get("effective_date"), "effective_date"),
    )


def _register_price_list(service: CurrencyService, request: Request) -> dict[str, Any]:
    return service.register_price_list(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        currency=require_currency(request.get("currency"), "currency"),
        unit_price=require_non_negative_int(request.get("unit_price"), "unit_price"),
    )


def handlers(service: CurrencyService) -> dict[str, Handler]:
    return {
        "set_store_currency": lambda request: _set_store_currency(service, request),
        "set_fx_rate": lambda request: _set_fx_rate(service, request),
        "register_price_list": lambda request: _register_price_list(service, request),
    }
