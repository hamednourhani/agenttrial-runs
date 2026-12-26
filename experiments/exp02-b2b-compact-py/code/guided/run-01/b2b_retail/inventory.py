from __future__ import annotations

from typing import Any

from .contract import Handler, Request
from .ledger import (
    EXTERNAL_VENDOR,
    OUTBOUND_CONSUMED,
    MovementRequest,
    StockLedger,
    dc_available_bucket,
)
from .master_data import MasterData
from .uom import require_unit
from .validation import require_positive_int, require_text


class InventoryService:
    """Stock-in / stock-out operations over the append-only ledger."""

    def __init__(self, *, master_data: MasterData, ledger: StockLedger) -> None:
        self._master = master_data
        self._ledger = ledger

    def stock_in(
        self,
        *,
        movement_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
    ) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        movement = self._ledger.record(
            MovementRequest(
                movement_id=movement_id,
                from_bucket=EXTERNAL_VENDOR,
                to_bucket=dc_available_bucket(dc_id),
                sku_id=sku.sku_id,
                quantity_each=sku.to_each(quantity, unit),
                cause_id=movement_id,
            )
        )
        return movement.to_dict()

    def stock_out(
        self,
        *,
        movement_id: str,
        dc_id: str,
        sku_id: str,
        quantity: int,
        unit: str,
    ) -> dict[str, Any]:
        self._master.require_dc(dc_id)
        sku = self._master.require_sku(sku_id)
        movement = self._ledger.record(
            MovementRequest(
                movement_id=movement_id,
                from_bucket=dc_available_bucket(dc_id),
                to_bucket=OUTBOUND_CONSUMED,
                sku_id=sku.sku_id,
                quantity_each=sku.to_each(quantity, unit),
                cause_id=movement_id,
            )
        )
        return movement.to_dict()

    def get_balance(self, *, bucket: str, sku_id: str) -> dict[str, Any]:
        sku = self._master.require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku.sku_id,
            "quantity_each": self._ledger.balance(bucket, sku.sku_id),
        }

    def export_ledger(self) -> dict[str, Any]:
        return {"movements": [movement.to_dict() for movement in self._ledger.movements()]}


# --- operation handlers ---------------------------------------------------


def _stock_in(service: InventoryService, request: Request) -> dict[str, Any]:
    return service.stock_in(
        movement_id=require_text(request.get("movement_id"), "movement_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
    )


def _stock_out(service: InventoryService, request: Request) -> dict[str, Any]:
    return service.stock_out(
        movement_id=require_text(request.get("movement_id"), "movement_id"),
        dc_id=require_text(request.get("dc_id"), "dc_id"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
        quantity=require_positive_int(request.get("quantity"), "quantity"),
        unit=require_unit(request.get("unit")),
    )


def _get_balance(service: InventoryService, request: Request) -> dict[str, Any]:
    return service.get_balance(
        bucket=require_text(request.get("bucket"), "bucket"),
        sku_id=require_text(request.get("sku_id"), "sku_id"),
    )


def _export_ledger(service: InventoryService, request: Request) -> dict[str, Any]:
    return service.export_ledger()


def handlers(service: InventoryService) -> dict[str, Handler]:
    return {
        "stock_in": lambda request: _stock_in(service, request),
        "stock_out": lambda request: _stock_out(service, request),
        "get_balance": lambda request: _get_balance(service, request),
        "export_ledger": lambda request: _export_ledger(service, request),
    }
