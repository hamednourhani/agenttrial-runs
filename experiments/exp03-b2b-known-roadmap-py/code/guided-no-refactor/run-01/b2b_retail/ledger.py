"""Append-only double-entry stock ledger and its stock movement operations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .contract import DomainError
from .master_data import UNITS, MasterData
from .validation import (
    require_enum,
    require_non_empty_text,
    require_positive_int,
)

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
DUPLICATE_MOVEMENT = "DUPLICATE_MOVEMENT"


def dc_available_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:QUARANTINE"


def dc_inbound_dock_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:INBOUND_DOCK"


def dc_outbound_staging_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:OUTBOUND_STAGING"


def store_on_hand_bucket(store_id: str) -> str:
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id: str) -> str:
    return f"VENDOR_CREDIT:{supplier_id}"


@dataclass(frozen=True)
class Movement:
    movement_id: str
    from_bucket: str
    to_bucket: str
    sku_id: str
    quantity_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "movement_id": self.movement_id,
            "from_bucket": self.from_bucket,
            "to_bucket": self.to_bucket,
            "sku_id": self.sku_id,
            "quantity_each": self.quantity_each,
        }


class StockLedger:
    """Append-only movement history with derived bucket balances (integral EACH)."""

    def __init__(self) -> None:
        self._movements: list[Movement] = []
        self._balances: dict[tuple[str, str], int] = {}
        self._movement_ids: set[str] = set()

    def balance(self, bucket: str, sku_id: str) -> int:
        return self._balances.get((bucket, sku_id), 0)

    def require_available(self, bucket: str, sku_id: str, quantity_each: int) -> None:
        if self.balance(bucket, sku_id) < quantity_each:
            raise DomainError(
                INSUFFICIENT_STOCK,
                f"Bucket '{bucket}' has insufficient stock for SKU '{sku_id}'.",
            )

    def movement_exists(self, movement_id: str) -> bool:
        return movement_id in self._movement_ids

    def post(
        self,
        movement_id: str,
        from_bucket: str,
        to_bucket: str,
        sku_id: str,
        quantity_each: int,
    ) -> Movement:
        """Atomically record a movement, rejecting duplicate ids or overdraws."""
        if type(quantity_each) is not int or quantity_each <= 0:
            raise DomainError("INVALID_INTEGER", "'quantity_each' must be a positive integer.")
        if movement_id in self._movement_ids:
            raise DomainError(DUPLICATE_MOVEMENT, f"Movement '{movement_id}' already exists.")
        if from_bucket != EXTERNAL_VENDOR:
            self.require_available(from_bucket, sku_id, quantity_each)
        movement = Movement(
            movement_id=movement_id,
            from_bucket=from_bucket,
            to_bucket=to_bucket,
            sku_id=sku_id,
            quantity_each=quantity_each,
        )
        self._movements.append(movement)
        self._movement_ids.add(movement_id)
        self._balances[(from_bucket, sku_id)] = (
            self.balance(from_bucket, sku_id) - quantity_each
        )
        self._balances[(to_bucket, sku_id)] = self.balance(to_bucket, sku_id) + quantity_each
        return movement

    def replayed_balance(self, bucket: str, sku_id: str) -> int:
        """Derive a bucket balance purely from the append-only movement history."""
        total = 0
        for movement in self._movements:
            if movement.sku_id != sku_id:
                continue
            if movement.to_bucket == bucket:
                total += movement.quantity_each
            if movement.from_bucket == bucket:
                total -= movement.quantity_each
        return total

    def adjust_materialized(self, bucket: str, sku_id: str, delta_each: int) -> int:
        """Shift the materialized projection only, leaving the movement history untouched."""
        if type(delta_each) is not int or delta_each == 0:
            raise DomainError("INVALID_INTEGER", "'delta_each' must be a non-zero integer.")
        updated = self.balance(bucket, sku_id) + delta_each
        self._balances[(bucket, sku_id)] = updated
        return updated

    def overwrite_materialized(self, bucket: str, sku_id: str, quantity_each: int) -> int:
        """Replace the materialized projection for a bucket with a replayed value."""
        if type(quantity_each) is not int:
            raise DomainError("INVALID_INTEGER", "'quantity_each' must be an integer.")
        self._balances[(bucket, sku_id)] = quantity_each
        return quantity_each

    def export(self) -> list[dict[str, Any]]:
        return [movement.to_dict() for movement in self._movements]


class LedgerService:
    """Operations over the stock ledger."""

    def __init__(self, master: MasterData, ledger: StockLedger) -> None:
        self._master = master
        self._ledger = ledger

    def stock_in(self, request: dict[str, Any]) -> dict[str, Any]:
        movement_id, dc_id, sku_id, quantity_each = self._parse_movement(request)
        movement = self._ledger.post(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available_bucket(dc_id),
            sku_id,
            quantity_each,
        )
        return movement.to_dict()

    def stock_out(self, request: dict[str, Any]) -> dict[str, Any]:
        movement_id, dc_id, sku_id, quantity_each = self._parse_movement(request)
        movement = self._ledger.post(
            movement_id,
            dc_available_bucket(dc_id),
            OUTBOUND_CONSUMED,
            sku_id,
            quantity_each,
        )
        return movement.to_dict()

    def get_balance(self, request: dict[str, Any]) -> dict[str, Any]:
        bucket = require_non_empty_text(request, "bucket")
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self._ledger.balance(bucket, sku_id),
        }

    def export_ledger(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"movements": self._ledger.export()}

    def _parse_movement(self, request: dict[str, Any]) -> tuple[str, str, str, int]:
        movement_id = require_non_empty_text(request, "movement_id")
        dc_id = require_non_empty_text(request, "dc_id")
        self._master.require_dc(dc_id)
        sku_id = require_non_empty_text(request, "sku_id")
        self._master.require_sku(sku_id)
        quantity = require_positive_int(request, "quantity")
        unit = require_enum(request, "unit", UNITS)
        return movement_id, dc_id, sku_id, self._master.to_each(sku_id, quantity, unit)
