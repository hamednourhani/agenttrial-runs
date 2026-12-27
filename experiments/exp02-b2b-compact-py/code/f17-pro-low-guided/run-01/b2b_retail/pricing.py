"""Multi-currency pricing: store FX rates and per-(SKU, supplier) price lists.

`PricingService` is the single owner of exchange-rate registration/lookup and of
price-list registration/lookup. The base currency is always `USD`; every
conversion between a store currency and the base uses strict integer floor
division and, once used by an order, is locked onto that order so later rate
changes never alter refunds.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contract import ERROR_NOT_FOUND, DomainError, Handler, Request
from .dates import require_iso_date
from .ledger import MovementScope
from .master_data import MasterData
from .validation import require_currency, require_non_negative_int, require_positive_int, require_text

BASE_CURRENCY = "USD"
IDENTITY_RATE_PPM = 1_000_000
PPM_DENOMINATOR = 1_000_000


def convert_amount(amount: int, rate_ppm: int) -> int:
    """Strict integer floor division conversion at a parts-per-million rate."""
    return (amount * rate_ppm) // PPM_DENOMINATOR


@dataclass(frozen=True)
class FxRate:
    """One registered exchange rate (parts per million) effective on a date."""

    from_currency: str
    to_currency: str
    rate_ppm: int
    effective_date: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_currency": self.from_currency,
            "to_currency": self.to_currency,
            "rate_ppm": self.rate_ppm,
            "effective_date": self.effective_date,
        }


class PricingService:
    """FX rates and price lists shared by every order-pricing path."""

    def __init__(self, *, master_data: MasterData, scope: MovementScope) -> None:
        self._master = master_data
        self._scope = scope
        # Registration order per (from, to) pair; a later append is "more recent".
        self._rates: dict[tuple[str, str], list[FxRate]] = {}
        self._price_lists: dict[tuple[str, str, str], int] = {}

    # --- FX rates ---------------------------------------------------------

    def set_fx_rate(
        self,
        *,
        from_currency: str,
        to_currency: str,
        rate_ppm: int,
        effective_date: str,
    ) -> dict[str, Any]:
        rate = FxRate(
            from_currency=from_currency,
            to_currency=to_currency,
            rate_ppm=rate_ppm,
            effective_date=effective_date,
        )
        self._rates.setdefault((from_currency, to_currency), []).append(rate)
        return rate.to_dict()

    def effective_rate(self, from_currency: str, to_currency: str) -> int:
        """The effective parts-per-million rate for a conversion, or `NOT_FOUND`.

        Date `d` is the request's `occurred_at` when present, else the business
        clock; with `d`, the latest-effective (most recently registered on ties)
        rate with `effective_date <= d` wins. With no date, the most recently
        registered rate wins. Same-currency conversions are the identity rate.
        """
        if from_currency == to_currency:
            return IDENTITY_RATE_PPM
        rates = self._rates.get((from_currency, to_currency), ())
        if not rates:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No FX rate registered for '{from_currency}' -> '{to_currency}'.",
            )
        d = self._scope.occurred_at()
        if d is None:
            return rates[-1].rate_ppm
        eligible = [rate for rate in rates if rate.effective_date <= d]
        if not eligible:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No FX rate registered for '{from_currency}' -> '{to_currency}' "
                f"effective on or before {d}.",
            )
        latest_date = max(rate.effective_date for rate in eligible)
        latest = [rate for rate in eligible if rate.effective_date == latest_date]
        return latest[-1].rate_ppm

    # --- price lists ------------------------------------------------------

    def register_price_list(
        self,
        *,
        sku_id: str,
        supplier_id: str,
        currency: str,
        unit_price: int,
    ) -> dict[str, Any]:
        self._master.require_sku(sku_id)
        self._master.require_supplier(supplier_id)
        self._price_lists[(sku_id, supplier_id, currency)] = unit_price
        return {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "currency": currency,
            "unit_price": unit_price,
        }

    def price_for(self, sku_id: str, supplier_id: str, currency: str) -> int | None:
        """The registered unit price for one (SKU, supplier, currency), or `None`."""
        return self._price_lists.get((sku_id, supplier_id, currency))


# --- operation handlers ---------------------------------------------------


def _set_fx_rate(service: PricingService, request: Request) -> dict[str, Any]:
    return service.set_fx_rate(
        from_currency=require_currency(request.get("from_currency"), "from_currency"),
        to_currency=require_currency(request.get("to_currency"), "to_currency"),
        rate_ppm=require_positive_int(request.get("rate_ppm"), "rate_ppm"),
        effective_date=require_iso_date(request.get("effective_date"), "effective_date"),
    )


def _register_price_list(service: PricingService, request: Request) -> dict[str, Any]:
    return service.register_price_list(
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        supplier_id=require_text(request.get("supplier_id"), "supplier_id"),
        currency=require_currency(request.get("currency"), "currency"),
        unit_price=require_non_negative_int(request.get("unit_price"), "unit_price"),
    )


def handlers(service: PricingService) -> dict[str, Handler]:
    return {
        "set_fx_rate": lambda request: _set_fx_rate(service, request),
        "register_price_list": lambda request: _register_price_list(service, request),
    }
