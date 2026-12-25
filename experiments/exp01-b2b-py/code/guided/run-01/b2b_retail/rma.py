"""Store-to-DC-to-vendor RMA returns: quarantine, disposition and credit reversal.

An RMA parks returned store stock in `DC:<dc>:QUARANTINE`; disposing it either
restocks the DC's AVAILABLE bucket or writes it off to the owning vendor's
credit bucket, and always reverses the store credit the return was booked at.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable

from b2b_retail.credit import CreditBook
from b2b_retail.errors import (
    duplicate_id,
    invalid_request,
    invalid_state,
    location_frozen,
    not_found,
)
from b2b_retail.ledger import MovementStamp, StockLedger
from b2b_retail.master_data import MasterData
from b2b_retail.outbox import EVENT_RMA_CREATED, EVENT_RMA_DISPOSED, EventOutbox
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.uom import convert_to_each, sku_pack

RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
ALLOWED_DISPOSITIONS: tuple[str, ...] = (
    DISPOSITION_RESTOCK,
    DISPOSITION_RETURN_TO_VENDOR,
)

# An RMA can only be disposed while its stock still sits in quarantine, so a
# second disposal is always rejected.
DISPOSABLE_STATUSES: tuple[str, ...] = (RMA_STATUS_IN_QUARANTINE,)


@dataclass(frozen=True)
class RmaDraft:
    """A shape-validated `create_rma` request, before any business rule."""

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity: int
    unit: str
    unit_credit: int
    reason: str


@dataclass(frozen=True)
class Rma:
    """An immutable stored return authorisation, its quantity expressed in EACH."""

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    total_credit: int
    reason: str
    status: str

    def to_dict(self) -> dict[str, Any]:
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


@dataclass(frozen=True)
class RmaDisposal:
    """A disposed RMA plus the store credit left after its reversal."""

    rma: Rma
    store_credit_used: int

    def to_dict(self) -> dict[str, Any]:
        return {**self.rma.to_dict(), "store_credit_used": self.store_credit_used}


class RmaBook:
    """Owns stored return authorisations; one instance per system."""

    def __init__(self) -> None:
        self._rmas: dict[str, Rma] = {}

    def exists(self, rma_id: str) -> bool:
        return rma_id in self._rmas

    def add(self, rma: Rma) -> Rma:
        if rma.rma_id in self._rmas:
            raise duplicate_id("rma", rma.rma_id)
        self._rmas[rma.rma_id] = rma
        return rma

    def replace(self, rma: Rma) -> Rma:
        """Store the next state of an existing RMA."""
        if rma.rma_id not in self._rmas:
            raise not_found("rma", rma.rma_id)
        self._rmas[rma.rma_id] = rma
        return rma

    def require(self, rma_id: str) -> Rma:
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise not_found("rma", rma_id)
        return rma


class RmaService:
    """Creates store returns into DC quarantine and disposes them once."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        freezes: FreezeRegistry,
        rmas: RmaBook,
        outbox: EventOutbox,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._credit = credit
        self._freezes = freezes
        self._rmas = rmas
        self._outbox = outbox
        self._dispositions: dict[str, Callable[[Rma, MovementStamp], str]] = {
            DISPOSITION_RESTOCK: self._restock,
            DISPOSITION_RETURN_TO_VENDOR: self._return_to_vendor,
        }

    def create(self, draft: RmaDraft, *, stamp: MovementStamp) -> Rma:
        """Move returned store stock into the DC's quarantine bucket."""
        if self._rmas.exists(draft.rma_id):
            raise duplicate_id("rma", draft.rma_id)
        store = self._master_data.require_store(draft.store_id)
        dc = self._master_data.require_dc(draft.dc_id)
        sku = self._master_data.require_sku(draft.sku_id)
        quantity_each = convert_to_each(sku_pack(sku), draft.quantity, draft.unit)
        self._ledger.record_rma_transfer(
            store.store_id,
            dc.dc_id,
            sku.sku_id,
            quantity_each,
            meta=stamp.for_entity(draft.rma_id),
        )
        rma = self._rmas.add(
            Rma(
                rma_id=draft.rma_id,
                store_id=store.store_id,
                dc_id=dc.dc_id,
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                total_credit=quantity_each * draft.unit_credit,
                reason=draft.reason,
                status=RMA_STATUS_IN_QUARANTINE,
            )
        )
        self._outbox.append(
            event_type=EVENT_RMA_CREATED,
            entity_id=rma.rma_id,
            store_id=rma.store_id,
            dc_id=rma.dc_id,
            sku_id=rma.sku_id,
            quantity_each=rma.quantity_each,
            amount=rma.total_credit,
        )
        return rma

    def dispose(
        self, rma_id: str, disposition: str, *, stamp: MovementStamp
    ) -> RmaDisposal:
        """Dispose a quarantined RMA and reverse the credit it was booked at.

        The disposition is resolved before any state changes, so an unknown
        disposition, a frozen location or an already disposed RMA rejects
        atomically.
        """
        rma = self._rmas.require(rma_id)
        if rma.status not in DISPOSABLE_STATUSES:
            raise invalid_state("rma", rma.rma_id, rma.status, DISPOSABLE_STATUSES)
        apply_disposition = self._dispositions.get(disposition)
        if apply_disposition is None:
            raise invalid_request(
                "disposition must be one of: " + ", ".join(ALLOWED_DISPOSITIONS) + "."
            )
        status = apply_disposition(rma, stamp)
        updated = self._rmas.replace(replace(rma, status=status))
        # The reversed credit belongs to the SKU's supplier bucket, while the
        # reported `store_credit_used` is the store's total across all buckets.
        self._credit.release(
            rma.store_id, self._supplier_id(rma), rma.total_credit
        )
        self._outbox.append(
            event_type=EVENT_RMA_DISPOSED,
            entity_id=updated.rma_id,
            store_id=updated.store_id,
            dc_id=updated.dc_id,
            sku_id=updated.sku_id,
            quantity_each=updated.quantity_each,
            amount=updated.total_credit,
        )
        return RmaDisposal(
            rma=updated,
            store_credit_used=self._credit.total_used(rma.store_id),
        )

    def _restock(self, rma: Rma, stamp: MovementStamp) -> str:
        """Return quarantined stock to the DC's AVAILABLE bucket."""
        self._require_unfrozen(rma.dc_id, rma.sku_id)
        self._ledger.record_rma_restock(
            rma.dc_id,
            rma.sku_id,
            rma.quantity_each,
            meta=stamp.for_entity(rma.rma_id),
        )
        return RMA_STATUS_RESTOCKED

    def _return_to_vendor(self, rma: Rma, stamp: MovementStamp) -> str:
        """Write quarantined stock off to the SKU's owning vendor's credit bucket."""
        self._ledger.record_rma_vendor_return(
            rma.dc_id,
            self._supplier_id(rma),
            rma.sku_id,
            rma.quantity_each,
            meta=stamp.for_entity(rma.rma_id),
        )
        return RMA_STATUS_RETURNED_TO_VENDOR

    def _supplier_id(self, rma: Rma) -> str:
        """Return the supplier an RMA's stock and credit belong to."""
        return self._master_data.require_sku(rma.sku_id).supplier_id

    def _require_unfrozen(self, dc_id: str, sku_id: str) -> None:
        """Reject a restock into a `(dc_id, sku_id)` frozen after ledger drift."""
        if self._freezes.is_frozen(dc_id, sku_id):
            raise location_frozen(dc_id, sku_id)
