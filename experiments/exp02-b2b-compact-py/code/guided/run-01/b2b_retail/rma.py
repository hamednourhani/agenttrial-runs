from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any

from .contract import (
    ERROR_CONFLICT,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .ledger import (
    MovementRequest,
    StockLedger,
    dc_available_bucket,
    dc_quarantine_bucket,
    store_on_hand_bucket,
    vendor_credit_bucket,
)
from .master_data import MasterData
from .outbox import EVENT_RMA_CREATED, EVENT_RMA_DISPOSED, EventOutbox
from .reconciliation import FreezeRegistry
from .uom import require_unit
from .validation import (
    optional_text,
    require_choice,
    require_non_negative_int,
    require_positive_int,
    require_text,
)

RMA_STATUS_IN_QUARANTINE = "IN_QUARANTINE"
RMA_STATUS_RESTOCKED = "RESTOCKED"
RMA_STATUS_RETURNED_TO_VENDOR = "RETURNED_TO_VENDOR"

DISPOSITION_RESTOCK = "RESTOCK"
DISPOSITION_RETURN_TO_VENDOR = "RETURN_TO_VENDOR"
DISPOSITIONS: tuple[str, ...] = (DISPOSITION_RESTOCK, DISPOSITION_RETURN_TO_VENDOR)


@dataclass(frozen=True)
class Rma:
    """A store-to-DC return awaiting disposition."""

    rma_id: str
    store_id: str
    dc_id: str
    sku_id: str
    quantity_each: int
    unit_credit: int
    total_credit: int
    reason: str
    status: str
    # Supplier bucket the return's credit reversal is refunded from.
    supplier_id: str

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
    """Store-to-DC-to-vendor returns, quarantine inventory, and store credit reversal."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        credit: CreditRegistry,
        outbox: EventOutbox,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._credit = credit
        self._outbox = outbox
        self._rmas: dict[str, Rma] = {}

    def create_rma(
        self,
        *,
        rma_id: str,
        store_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
        unit_credit: int,
        reason: str,
        supplier_id: str | None = None,
    ) -> dict[str, Any]:
        if rma_id in self._rmas:
            raise DomainError(ERROR_CONFLICT, f"RMA '{rma_id}' already exists.")
        self._master.require_store(store_id)
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        resolved_supplier_id = self._master.line_supplier_id(sku.sku_id, supplier_id)
        quantity_each = sku.to_each(quantity, unit)
        self._ledger.record(
            MovementRequest(
                movement_id=f"RMA:{rma_id}:QUARANTINE",
                from_bucket=store_on_hand_bucket(store_id),
                to_bucket=dc_quarantine_bucket(dc_id),
                sku_id=sku.sku_id,
                quantity_each=quantity_each,
                cause_id=rma_id,
            )
        )
        rma = Rma(
            rma_id=rma_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            unit_credit=unit_credit,
            total_credit=quantity_each * unit_credit,
            reason=reason,
            status=RMA_STATUS_IN_QUARANTINE,
            supplier_id=resolved_supplier_id,
        )
        self._rmas[rma_id] = rma
        self._record_event(EVENT_RMA_CREATED, rma)
        return rma.to_dict()

    def register_recall_rma(
        self,
        *,
        rma_id: str,
        store_id: str,
        dc_id: str,
        sku_id: str,
        quantity_each: int,
        reason: str,
    ) -> str:
        """Record a zero-credit recall RMA for stock a recall already quarantined.

        The recall moves the stock into `DC:<dc_id>:QUARANTINE` itself and owns
        the outbox event, so this only registers the RMA record: no ledger
        movement, no credit reversal, and no `RMA_CREATED` event.
        """
        if rma_id in self._rmas:
            raise DomainError(ERROR_CONFLICT, f"RMA '{rma_id}' already exists.")
        sku = self._master.require_sku(sku_id)
        self._rmas[rma_id] = Rma(
            rma_id=rma_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=sku.sku_id,
            quantity_each=quantity_each,
            unit_credit=0,
            total_credit=0,
            reason=reason,
            status=RMA_STATUS_IN_QUARANTINE,
            supplier_id=self._master.line_supplier_id(sku.sku_id, None),
        )
        return rma_id

    def dispose_rma(self, *, rma_id: str, disposition: str) -> dict[str, Any]:
        rma = self._require(rma_id)
        if rma.status != RMA_STATUS_IN_QUARANTINE:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"RMA '{rma_id}' is '{rma.status}' and cannot be disposed again.",
            )
        source_bucket = dc_quarantine_bucket(rma.dc_id)
        if disposition == DISPOSITION_RESTOCK:
            self._freezes.require_unfrozen(rma.dc_id, (rma.sku_id,))
            target_bucket = dc_available_bucket(rma.dc_id)
            movement_id = f"RMA:{rma.rma_id}:RESTOCK"
            new_status = RMA_STATUS_RESTOCKED
        elif disposition == DISPOSITION_RETURN_TO_VENDOR:
            supplier_id = self._master.require_sku(rma.sku_id).supplier_id
            target_bucket = vendor_credit_bucket(supplier_id)
            movement_id = f"RMA:{rma.rma_id}:VENDOR"
            new_status = RMA_STATUS_RETURNED_TO_VENDOR
        else:
            raise DomainError(
                ERROR_VALIDATION, f"Unknown disposition: '{disposition}'."
            )

        self._ledger.record(
            MovementRequest(
                movement_id=movement_id,
                from_bucket=source_bucket,
                to_bucket=target_bucket,
                sku_id=rma.sku_id,
                quantity_each=rma.quantity_each,
                cause_id=rma.rma_id,
            )
        )
        updated = replace(rma, status=new_status)
        self._rmas[rma_id] = updated
        # The reversal refunds the RMA's supplier bucket (SKU default unless given).
        self._credit.reverse(rma.store_id, rma.supplier_id, rma.total_credit)
        self._record_event(EVENT_RMA_DISPOSED, updated)
        return {
            **updated.to_dict(),
            "store_credit_used": self._credit.store_used(rma.store_id),
        }

    def _record_event(self, event_type: str, rma: Rma) -> None:
        """Append one RMA outbox event with the RMA's quantity and total credit."""
        self._outbox.append(
            event_type=event_type,
            entity_id=rma.rma_id,
            store_id=rma.store_id,
            dc_id=rma.dc_id,
            sku_id=rma.sku_id,
            quantity_each=rma.quantity_each,
            amount=rma.total_credit,
        )

    def _require(self, rma_id: str) -> Rma:
        rma = self._rmas.get(rma_id)
        if rma is None:
            raise DomainError(ERROR_NOT_FOUND, f"RMA '{rma_id}' does not exist.")
        return rma

    # --- whole-state snapshots -------------------------------------------

    def snapshot_state(self) -> Any:
        """Deep-copied view of every stored RMA (and the recall RMAs among them)."""
        return copy.deepcopy({"rmas": self._rmas})

    def restore_state(self, snapshot: Any) -> None:
        """Replace the RMA registry with a fresh deep copy of `snapshot`."""
        self._rmas = copy.deepcopy(snapshot["rmas"])


# --- operation handlers ---------------------------------------------------


def _create_rma(service: RmaService, request: Request) -> dict[str, Any]:
    return service.create_rma(
        rma_id=require_text(request.get("rma_id"), "rma_id"),
        store_id=require_text(request.get("store_id"), "store_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
        unit_credit=require_non_negative_int(request.get("unit_credit"), "unit_credit"),
        reason=require_text(request.get("reason"), "reason"),
        supplier_id=optional_text(request, "supplier_id"),
    )


def _dispose_rma(service: RmaService, request: Request) -> dict[str, Any]:
    return service.dispose_rma(
        rma_id=require_text(request.get("rma_id"), "rma_id"),
        disposition=require_choice(
            request.get("disposition"), "disposition", DISPOSITIONS
        ),
    )


def handlers(service: RmaService) -> dict[str, Handler]:
    return {
        "create_rma": lambda request: _create_rma(service, request),
        "dispose_rma": lambda request: _dispose_rma(service, request),
    }
