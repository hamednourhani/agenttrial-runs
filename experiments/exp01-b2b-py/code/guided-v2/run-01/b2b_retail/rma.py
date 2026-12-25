"""Store-to-DC-to-vendor RMA returns: quarantine, disposition and store credit.

Creating an RMA takes EACH stock out of ``STORE:<store>:ON_HAND`` and parks it
in ``DC:<dc>:QUARANTINE`` together with the credit the store would reclaim.
Disposing it either restocks the DC's ``AVAILABLE`` bucket (rejected when the
``(dc_id, sku_id)`` pair is frozen) or returns the units to their vendor into
``VENDOR_CREDIT:<supplier>``; either way the store's credit bucket for the SKU's
default supplier is released by the RMA's ``total_credit``, floored at zero, and
``store_credit_used`` reports the store's total committed credit across every
supplier.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .business_clock import BusinessClock
from .credit import CreditBook
from .errors import DomainError
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from .master_data import MasterDataCatalog
from .models import CauseRef, Sku
from .outbox import EVENT_RMA_CREATED, EVENT_RMA_DISPOSED, EventOutbox
from .reconciliation import FreezeBook
from .uom import UOM_UNITS, convert_to_each
from .validation import (
    optional_iso_date,
    require_choice,
    require_int,
    require_non_empty_str,
)

RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

RMA_DISPOSITION_RESTOCK = "RESTOCK"
RMA_DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
RMA_DISPOSITIONS: tuple[str, ...] = (
    RMA_DISPOSITION_RESTOCK,
    RMA_DISPOSITION_RETURN_TO_VENDOR,
)


def rma_quarantine_movement_id(rma_id: str) -> str:
    """Return the deterministic ledger movement id of an RMA's store leg."""
    return f"RMA:{rma_id}:QUARANTINE"


def rma_disposal_movement_id(rma_id: str) -> str:
    """Return the deterministic ledger movement id of an RMA's disposal leg."""
    return f"RMA:{rma_id}:DISPOSE"


@dataclass(frozen=True)
class Rma:
    """An immutable returned-merchandise authorization, quantities in EACH."""

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_credit: int
    reason: str
    status: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "rma_id": self.rma_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
            "total_credit": self.total_credit,
            "reason": self.reason,
            "status": self.status,
        }

    def with_status(self, status: str) -> Rma:
        """Return a copy of this RMA carrying ``status``."""
        return replace(self, status=status)


@dataclass(frozen=True)
class RmaDraft:
    """Validated ``create_rma`` request fields, still in the request unit.

    ``occurred_at`` is the movement business date the request named, or ``None``
    to take the business clock date when it is set.
    """

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity: int
    unit: str
    unit_credit: int
    reason: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class RmaDisposal:
    """Validated ``dispose_rma`` request fields."""

    rma_id: str
    disposition: str
    occurred_at: str | None = None


@dataclass(frozen=True)
class RmaDisposalResult:
    """The disposed RMA plus the store credit still committed after release."""

    rma: Rma
    store_credit_used: int

    def as_dict(self) -> dict[str, Any]:
        return {
            **self.rma.as_dict(),
            "store_credit_used": self.store_credit_used,
        }


class RmaBook:
    """Per-instance registry of RMAs, keyed by ``rma_id``."""

    def __init__(self) -> None:
        self._rmas: dict[str, Rma] = {}

    def has(self, rma_id: str) -> bool:
        return rma_id in self._rmas

    def add(self, rma: Rma) -> None:
        if rma.rma_id in self._rmas:
            raise DomainError(
                "CONFLICT", f"RMA '{rma.rma_id}' already exists."
            )
        self._rmas[rma.rma_id] = rma

    def replace(self, rma: Rma) -> None:
        """Store ``rma`` in place of the existing version with the same id."""
        if rma.rma_id not in self._rmas:
            raise DomainError("NOT_FOUND", f"Unknown RMA: '{rma.rma_id}'.")
        self._rmas[rma.rma_id] = rma

    def get(self, rma_id: str) -> Rma:
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise DomainError("NOT_FOUND", f"Unknown RMA: '{rma_id}'.")
        return rma


def parse_rma(request: dict[str, Any]) -> RmaDraft:
    """Validate the field shapes of a ``create_rma`` request."""
    return RmaDraft(
        rma_id=require_non_empty_str(request, "rma_id"),
        store_id=require_non_empty_str(request, "store_id"),
        dc_id=require_non_empty_str(request, "dc_id"),
        sku_id=require_non_empty_str(request, "sku_id"),
        quantity=require_int(request, "quantity", minimum=1),
        unit=require_choice(request, "unit", UOM_UNITS),
        unit_credit=require_int(request, "unit_credit", minimum=0),
        reason=require_non_empty_str(request, "reason"),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


def parse_rma_disposal(request: dict[str, Any]) -> RmaDisposal:
    """Validate the field shapes of a ``dispose_rma`` request."""
    return RmaDisposal(
        rma_id=require_non_empty_str(request, "rma_id"),
        disposition=require_choice(request, "disposition", RMA_DISPOSITIONS),
        occurred_at=optional_iso_date(request, "occurred_at"),
    )


class RmaService:
    """Creates quarantined RMAs and disposes them to restock or vendor credit."""

    def __init__(
        self,
        *,
        catalog: MasterDataCatalog,
        ledger: StockLedger,
        freezes: FreezeBook,
        credit: CreditBook,
        rmas: RmaBook,
        clock: BusinessClock,
        outbox: EventOutbox,
    ) -> None:
        self._catalog = catalog
        self._ledger = ledger
        self._freezes = freezes
        self._credit = credit
        self._rmas = rmas
        self._clock = clock
        self._outbox = outbox

    def create(self, draft: RmaDraft) -> Rma:
        """Move store on-hand stock into DC quarantine and record its credit."""
        if self._rmas.has(draft.rma_id):
            raise DomainError(
                "CONFLICT", f"RMA '{draft.rma_id}' already exists."
            )
        store = self._catalog.get_store(draft.store_id)
        dc = self._catalog.get_dc(draft.dc_id)
        sku = self._catalog.get_sku(draft.sku_id)
        quantity_each = convert_to_each(sku, draft.quantity, draft.unit)
        on_hand_bucket = store_on_hand_bucket(store.store_id)
        if self._ledger.balance(on_hand_bucket, sku.sku_id) < quantity_each:
            raise DomainError(
                "INSUFFICIENT_STOCK",
                f"Store '{store.store_id}' does not hold {quantity_each} EACH "
                f"on-hand of sku '{sku.sku_id}'.",
            )
        rma = Rma(
            rma_id=draft.rma_id,
            store_id=store.store_id,
            dc_id=dc.dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            total_credit=quantity_each * draft.unit_credit,
            reason=draft.reason,
            status=RMA_STATUS_IN_QUARANTINE,
        )
        self._ledger.record(
            movement_id=rma_quarantine_movement_id(rma.rma_id),
            from_bucket=on_hand_bucket,
            to_bucket=dc_quarantine_bucket(dc.dc_id),
            sku_id=rma.sku_id,
            quantity_each=quantity_each,
            occurred_at=self._clock.date_or_clock(draft.occurred_at),
            cause_ref=CauseRef(op="create_rma", id=rma.rma_id),
        )
        self._rmas.add(rma)
        self._record_event(EVENT_RMA_CREATED, rma)
        return rma

    def dispose(self, disposal: RmaDisposal) -> RmaDisposalResult:
        """Land a quarantined RMA and release the store's credit for its supplier."""
        rma = self._rmas.get(disposal.rma_id)
        if rma.status != RMA_STATUS_IN_QUARANTINE:
            raise DomainError(
                "INVALID_STATE",
                f"RMA '{rma.rma_id}' cannot be disposed "
                f"from status '{rma.status}'.",
            )
        sku = self._catalog.get_sku(rma.sku_id)
        to_bucket, status = self._disposition_target(
            rma, sku, disposal.disposition
        )
        self._ledger.record(
            movement_id=rma_disposal_movement_id(rma.rma_id),
            from_bucket=dc_quarantine_bucket(rma.dc_id),
            to_bucket=to_bucket,
            sku_id=rma.sku_id,
            quantity_each=rma.quantity_each,
            occurred_at=self._clock.date_or_clock(disposal.occurred_at),
            cause_ref=CauseRef(op="dispose_rma", id=rma.rma_id),
        )
        disposed = rma.with_status(status)
        self._rmas.replace(disposed)
        self._credit.release(
            disposed.store_id, sku.supplier_id, disposed.total_credit
        )
        self._record_event(EVENT_RMA_DISPOSED, disposed)
        return RmaDisposalResult(
            rma=disposed,
            store_credit_used=self._credit.used_total(disposed.store_id),
        )

    def _record_event(self, event_type: str, rma: Rma) -> None:
        """Append the outbox event of one RMA transition (quantity and credit)."""
        self._outbox.append(
            event_type,
            entity_id=rma.rma_id,
            store_id=rma.store_id,
            dc_id=rma.dc_id,
            sku_id=rma.sku_id,
            quantity_each=rma.quantity_each,
            amount=rma.total_credit,
        )

    def _disposition_target(
        self, rma: Rma, sku: Sku, disposition: str
    ) -> tuple[str, str]:
        """Return the destination bucket and resulting status of a disposition."""
        if disposition == RMA_DISPOSITION_RESTOCK:
            self._freezes.assert_not_frozen(rma.dc_id, rma.sku_id)
            return dc_available_bucket(rma.dc_id), RMA_STATUS_RESTOCKED
        if disposition == RMA_DISPOSITION_RETURN_TO_VENDOR:
            return (
                vendor_credit_bucket(sku.supplier_id),
                RMA_STATUS_RETURNED_TO_VENDOR,
            )
        raise DomainError(
            "VALIDATION",
            f"'disposition' must be one of {list(RMA_DISPOSITIONS)}.",
        )
