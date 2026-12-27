"""Reverse logistics (RMA): store returns into DC quarantine and their disposition."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .contract import DomainError
from .credit import CreditService
from .ledger import (
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from .master_data import UNITS, MasterData
from .outbox import RMA_CREATED, RMA_DISPOSED, EventOutbox
from .purchase_orders import DUPLICATE_ENTITY, INVALID_STATE, NOT_FOUND
from .reconciliation import FreezeRegistry
from .validation import (
    require_enum,
    require_non_empty_text,
    require_positive_int,
    require_strict_int,
)

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
DISPOSITIONS: tuple[str, ...] = (DISPOSITION_RESTOCK, DISPOSITION_RETURN_TO_VENDOR)

STATUS_IN_QUARANTINE = "IN_QUARANTINE"
STATUS_RESTOCKED = "RESTOCKED"
STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"


@dataclass(frozen=True)
class Rma:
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


class RmaService:
    """Store-to-DC-to-vendor returns that move stock and reverse store credit."""

    def __init__(
        self,
        master: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        credit: CreditService,
        outbox: EventOutbox,
    ) -> None:
        self._master = master
        self._ledger = ledger
        self._freezes = freezes
        self._credit = credit
        self._outbox = outbox
        self._rmas: dict[str, Rma] = {}

    def create_rma(self, request: dict[str, Any]) -> dict[str, Any]:
        rma_id = require_non_empty_text(request, "rma_id")
        if rma_id in self._rmas:
            raise DomainError(DUPLICATE_ENTITY, f"RMA '{rma_id}' already exists.")
        store_id = require_non_empty_text(request, "store_id")
        self._master.require_store(store_id)
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        unit_credit = require_strict_int(request, "unit_credit", min_value=0)
        reason = require_non_empty_text(request, "reason")
        quantity_each = self._master.to_each(sku_id, quantity, unit)

        store_bucket = store_on_hand_bucket(store_id)
        self._ledger.require_available(store_bucket, sku_id, quantity_each)
        self._ledger.post(
            f"RMA:{rma_id}:TO_QUARANTINE",
            store_bucket,
            dc_quarantine_bucket(dc_id),
            sku_id,
            quantity_each,
        )
        rma = Rma(
            rma_id=rma_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku_id,
            quantity_each=quantity_each,
            total_credit=quantity_each * unit_credit,
            reason=reason,
            status=STATUS_IN_QUARANTINE,
        )
        self._rmas[rma_id] = rma
        self._outbox.append(
            RMA_CREATED,
            entity_id=rma.rma_id,
            store_id=rma.store_id,
            dc_id=rma.dc_id,
            sku_id=rma.sku_id,
            quantity_each=rma.quantity_each,
            amount=rma.total_credit,
        )
        return rma.to_dict()

    def dispose_rma(self, request: dict[str, Any]) -> dict[str, Any]:
        rma_id = require_non_empty_text(request, "rma_id")
        disposition = require_enum(request, "disposition", DISPOSITIONS)
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise DomainError(NOT_FOUND, f"Unknown RMA: '{rma_id}'.")
        if rma.status != STATUS_IN_QUARANTINE:
            raise DomainError(
                INVALID_STATE,
                f"RMA '{rma_id}' is in status '{rma.status}', expected "
                f"'{STATUS_IN_QUARANTINE}'.",
            )
        quarantine_bucket = dc_quarantine_bucket(rma.dc_id)
        self._ledger.require_available(quarantine_bucket, rma.sku_id, rma.quantity_each)
        sku = self._master.require_sku(rma.sku_id)

        if disposition == DISPOSITION_RESTOCK:
            self._freezes.require_unfrozen(rma.dc_id, [rma.sku_id])
            to_bucket = dc_available_bucket(rma.dc_id)
            new_status = STATUS_RESTOCKED
        else:
            to_bucket = vendor_credit_bucket(sku.supplier_id)
            new_status = STATUS_RETURNED_TO_VENDOR

        self._ledger.post(
            f"RMA:{rma_id}:DISPOSE",
            quarantine_bucket,
            to_bucket,
            rma.sku_id,
            rma.quantity_each,
        )
        updated = replace(rma, status=new_status)
        self._rmas[rma_id] = updated
        self._credit.refund(rma.store_id, sku.supplier_id, rma.total_credit)
        self._outbox.append(
            RMA_DISPOSED,
            entity_id=updated.rma_id,
            store_id=updated.store_id,
            dc_id=updated.dc_id,
            sku_id=updated.sku_id,
            quantity_each=updated.quantity_each,
            amount=updated.total_credit,
        )
        payload = updated.to_dict()
        payload["store_credit_used"] = self._credit.total_credit_used(rma.store_id)
        return payload
