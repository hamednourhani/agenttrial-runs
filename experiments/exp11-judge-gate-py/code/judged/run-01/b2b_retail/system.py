"""In-memory B2B retail system.

Implements:
  * Part 1 - Core domain master data + strict integral UOM conversion
  * Part 2 - Append-only double-entry stock ledger
  * Part 3 - Store replenishment PO submission (credit + DC reservation)
  * Part 4 - Inbound supplier receiving (EDI 855 + GRN)
  * Part 5 - WMS dispatch ingestion with idempotency
  * Part 6 - Ledger reconciliation, drift injection & projection rebuild
  * Part 7 - Multi-DC affinity routing, order splitting & backorders
  * Part 10 - Batch / lot expiry tracking & First-Expired-First-Out reservations
  * Part 11 - Cross-echelon available-to-promise (ATP) query
  * Part 12 - Out-of-order store receipt ingestion (convergent with dispatch)
  * Part 13 - Store receipt discrepancies & reverse logistics (RMA)

The whole system is pure standard-library Python with no external state.
Every ``create_system()`` call returns a brand-new, fully isolated instance.
"""

from __future__ import annotations

import copy
import re
from datetime import date as _date
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

__all__ = ["RetailSystem", "create_system", "OperationError"]


# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

VALID_TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")
VALID_UNITS = ("EACH", "CASE", "PALLET")

EXTERNAL_VENDOR = "EXTERNAL_VENDOR"
OUTBOUND_CONSUMED = "OUTBOUND_CONSUMED"
IN_TRANSIT = "IN_TRANSIT"
IN_TRANSIT_INTER_DC = "IN_TRANSIT_INTER_DC"
LOSS_EXPIRED = "LOSS:EXPIRED"
LOSS_UNSELLABLE = "LOSS:UNSELLABLE"

# Supplier PO statuses that still represent inbound (not yet received) stock.
INBOUND_SUPPLIER_PO_STATUSES = (
    "CREATED",
    "ACKNOWLEDGED",
    "PARTIALLY_RECEIVED",
)

ENTITY_TYPES = ("supplier", "dc", "store", "sku")

TIER_WEIGHTS = {
    "FLAGSHIP": 3,
    "STANDARD": 2,
    "OUTLET": 1,
}


# --------------------------------------------------------------------------
# Errors / envelope helpers
# --------------------------------------------------------------------------

class OperationError(Exception):
    """Domain-level failure carrying a short machine readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _ok(data: Any) -> Dict[str, Any]:
    return {"ok": True, "data": data}


def _fail(code: str, message: str) -> Dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


# --------------------------------------------------------------------------
# Bucket naming
# --------------------------------------------------------------------------

def dc_available_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:AVAILABLE"


def dc_reserved_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:RESERVED"


def dc_quarantine_bucket(dc_id: str) -> str:
    return f"DC:{dc_id}:QUARANTINE"


def store_on_hand_bucket(store_id: str) -> str:
    return f"STORE:{store_id}:ON_HAND"


def vendor_credit_bucket(supplier_id: str) -> str:
    return f"VENDOR_CREDIT:{supplier_id}"


# --------------------------------------------------------------------------
# Strict validation helpers
# --------------------------------------------------------------------------

_MISSING = object()


def _nonempty_str(mapping: Mapping[str, Any], key: str, label: Optional[str] = None) -> str:
    """Return a required, non-empty (after strip) string field."""
    name = label or key
    value = mapping.get(key, _MISSING)
    if value is _MISSING:
        raise OperationError("VALIDATION_ERROR", f"missing required field '{name}'")
    if not isinstance(value, str):
        raise OperationError("VALIDATION_ERROR", f"'{name}' must be a string")
    if value.strip() == "":
        raise OperationError("VALIDATION_ERROR", f"'{name}' must be a non-empty string")
    return value


def _strict_int(
    mapping: Mapping[str, Any],
    key: str,
    *,
    label: Optional[str] = None,
    positive: bool = False,
    non_negative: bool = False,
) -> int:
    """Return a required strictly-integral field (bool/float/str rejected)."""
    name = label or key
    value = mapping.get(key, _MISSING)
    if value is _MISSING:
        raise OperationError("VALIDATION_ERROR", f"missing required field '{name}'")
    if type(value) is not int:  # noqa: E721 - deliberately strict (rejects bool)
        raise OperationError("VALIDATION_ERROR", f"'{name}' must be an integer")
    if positive and value <= 0:
        raise OperationError("VALIDATION_ERROR", f"'{name}' must be greater than 0")
    if non_negative and value < 0:
        raise OperationError("VALIDATION_ERROR", f"'{name}' must be >= 0")
    return value


def _optional_strict_bool(
    mapping: Mapping[str, Any],
    key: str,
    *,
    default: bool = False,
    label: Optional[str] = None,
) -> bool:
    """Return an optional strictly-boolean field (ints/None/str rejected)."""
    name = label or key
    if key not in mapping:
        return default
    value = mapping[key]
    if type(value) is not bool:  # noqa: E721 - deliberately strict
        raise OperationError("VALIDATION_ERROR", f"'{name}' must be a boolean")
    return value


def _unit(mapping: Mapping[str, Any], key: str = "unit", label: Optional[str] = None) -> str:
    name = label or key
    value = _nonempty_str(mapping, key, label=name)
    if value not in VALID_UNITS:
        raise OperationError(
            "VALIDATION_ERROR",
            f"'{name}' must be one of {', '.join(VALID_UNITS)}",
        )
    return value


# Strict "YYYY-MM-DD": ASCII digits only (no unicode digits), exactly 10 chars.
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _parse_strict_date(value: Any, name: str) -> str:
    """Validate a strict 10-character ISO calendar date, returning it as-is."""
    if not isinstance(value, str):
        raise OperationError(
            "VALIDATION_ERROR", f"'{name}' must be a 'YYYY-MM-DD' date string"
        )
    if _ISO_DATE_RE.fullmatch(value) is None:
        raise OperationError(
            "VALIDATION_ERROR", f"'{name}' must be a 'YYYY-MM-DD' date string"
        )
    try:
        _date(int(value[0:4]), int(value[5:7]), int(value[8:10]))
    except ValueError:
        raise OperationError(
            "VALIDATION_ERROR", f"'{name}' is not a valid calendar date: {value!r}"
        )
    return value


def _strict_date(
    mapping: Mapping[str, Any],
    key: str = "as_of_date",
    *,
    label: Optional[str] = None,
    required: bool = True,
) -> Optional[str]:
    """Return a required/optional strict ISO date field (``None`` when absent)."""
    name = label or key
    value = mapping.get(key, _MISSING)
    if value is _MISSING or value is None:
        if required:
            raise OperationError("VALIDATION_ERROR", f"missing required field '{name}'")
        return None
    return _parse_strict_date(value, name)


def _clone(value: Any) -> Any:
    return copy.deepcopy(value)


# --------------------------------------------------------------------------
# System
# --------------------------------------------------------------------------

class RetailSystem:
    """A single, isolated, in-memory B2B retail system instance."""

    def __init__(self) -> None:
        # ---- Part 1: master data -----------------------------------------
        self._suppliers: Dict[str, Dict[str, Any]] = {}
        self._dcs: Dict[str, Dict[str, Any]] = {}
        self._stores: Dict[str, Dict[str, Any]] = {}
        self._skus: Dict[str, Dict[str, Any]] = {}
        # credit_used is tracked outside the stored store entity.
        self._store_credit_used: Dict[str, int] = {}

        # ---- Part 2: append-only ledger ----------------------------------
        self._movements: List[Dict[str, Any]] = []
        self._movement_ids: set = set()
        self._auto_movement_counter = 0
        # Derived double-entry balances keyed by (bucket, sku_id). Always kept
        # in sync with the append-only movement list by _record_movement.
        self._balances: Dict[Any, int] = {}

        # ---- Part 3: replenishment POs -----------------------------------
        self._pos: Dict[str, Dict[str, Any]] = {}

        # ---- Part 4: supplier POs / GRNs ---------------------------------
        self._supplier_pos: Dict[str, Dict[str, Any]] = {}
        self._grn_ids: set = set()

        # ---- Part 5: WMS dispatch idempotency ----------------------------
        self._dispatch_by_event: Dict[str, Dict[str, Any]] = {}
        self._dispatch_by_key: Dict[str, Dict[str, Any]] = {}
        # PO -> shipment_id recorded when the WMS dispatch lands.
        self._dispatch_shipments: Dict[str, str] = {}

        # ---- Part 12: out-of-order store receipts ------------------------
        self._receipt_by_event: Dict[str, Dict[str, Any]] = {}
        self._receipt_by_key: Dict[str, Dict[str, Any]] = {}
        # PO -> shipment_id of a receipt that arrived before the dispatch.
        self._pending_receipt_shipments: Dict[str, str] = {}

        # ---- Part 13: store discrepancies & RMA --------------------------
        self._discrepancy_receipt_ids: set = set()
        self._rmas: Dict[str, Dict[str, Any]] = {}

        # ---- Part 6: reconciliation / drift ------------------------------
        # Frozen (dc_id, sku_id) pairs: while frozen, submit_po requests
        # touching the pair are rejected atomically.
        self._frozen: set = set()

        # ---- Part 7: multi-DC affinity routing ---------------------------
        self._store_dc_affinity: Dict[str, List[str]] = {}

        # ---- Inter-DC stock transfers ------------------------------------
        self._transfers: Dict[str, Dict[str, Any]] = {}

        # ---- Priority fair-share allocations -----------------------------
        self._allocations: Dict[str, Dict[str, Any]] = {}

        # ---- Batch / FEFO lot tracking -----------------------------------
        self._lots: Dict[str, Dict[str, Any]] = {}

        self._ops: Dict[str, Callable[[Dict[str, Any]], Any]] = {
            "register_supplier": self._op_register_supplier,
            "register_dc": self._op_register_dc,
            "register_store": self._op_register_store,
            "register_sku": self._op_register_sku,
            "convert_uom": self._op_convert_uom,
            "get_entity": self._op_get_entity,
            "stock_in": self._op_stock_in,
            "stock_out": self._op_stock_out,
            "get_balance": self._op_get_balance,
            "export_ledger": self._op_export_ledger,
            "submit_po": self._op_submit_po,
            "get_po": self._op_get_po,
            "create_supplier_po": self._op_create_supplier_po,
            "acknowledge_supplier_po": self._op_acknowledge_supplier_po,
            "receive_supplier_goods": self._op_receive_supplier_goods,
            "ingest_wms_dispatch": self._op_ingest_wms_dispatch,
            "ingest_store_receipt": self._op_ingest_store_receipt,
            "inject_balance_drift": self._op_inject_balance_drift,
            "reconcile_sku": self._op_reconcile_sku,
            "rebuild_projection": self._op_rebuild_projection,
            "set_store_dc_affinity": self._op_set_store_dc_affinity,
            "initiate_dc_transfer": self._op_initiate_dc_transfer,
            "complete_dc_transfer": self._op_complete_dc_transfer,
            "get_transfer": self._op_get_transfer,
            "allocate_fair_share": self._op_allocate_fair_share,
            "receive_lot": self._op_receive_lot,
            "reserve_fefo_po": self._op_reserve_fefo_po,
            "quarantine_expired_lots": self._op_quarantine_expired_lots,
            "get_atp": self._op_get_atp,
            "record_store_discrepancy_receipt": self._op_record_store_discrepancy_receipt,
            "create_rma": self._op_create_rma,
            "dispose_rma": self._op_dispose_rma,
        }

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def handle(self, request: Any) -> Dict[str, Any]:
        """Dispatch a request. Never raises; always returns a plain dict."""
        try:
            if not isinstance(request, dict):
                return _fail("INVALID_REQUEST", "request must be a dict")
            op = request.get("op")
            if not isinstance(op, str) or op.strip() == "":
                return _fail("INVALID_REQUEST", "request requires a non-empty string 'op'")
            handler = self._ops.get(op)
            if handler is None:
                return _fail("UNKNOWN_OP", f"unknown operation: {op!r}")
            data = handler(request)
            return _ok(data)
        except OperationError as exc:
            return _fail(exc.code, exc.message)
        except Exception as exc:  # pragma: no cover - defensive
            return _fail("INTERNAL_ERROR", str(exc))

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_supplier(self, supplier_id: str) -> Dict[str, Any]:
        supplier = self._suppliers.get(supplier_id)
        if supplier is None:
            raise OperationError("NOT_FOUND", f"unknown supplier_id {supplier_id!r}")
        return supplier

    def _require_dc(self, dc_id: str) -> Dict[str, Any]:
        dc = self._dcs.get(dc_id)
        if dc is None:
            raise OperationError("NOT_FOUND", f"unknown dc_id {dc_id!r}")
        return dc

    def _require_store(self, store_id: str) -> Dict[str, Any]:
        store = self._stores.get(store_id)
        if store is None:
            raise OperationError("NOT_FOUND", f"unknown store_id {store_id!r}")
        return store

    def _require_sku(self, sku_id: str) -> Dict[str, Any]:
        sku = self._skus.get(sku_id)
        if sku is None:
            raise OperationError("NOT_FOUND", f"unknown sku_id {sku_id!r}")
        return sku

    @staticmethod
    def _to_each(sku: Mapping[str, Any], quantity: int, unit: str) -> int:
        """Convert a strict-int quantity in ``unit`` to integral EACH."""
        if unit == "EACH":
            return quantity
        if unit == "CASE":
            return quantity * sku["units_per_case"]
        if unit == "PALLET":
            return quantity * sku["cases_per_pallet"] * sku["units_per_case"]
        raise OperationError("VALIDATION_ERROR", f"invalid unit {unit!r}")

    def _balance(self, bucket: str, sku_id: str) -> int:
        """Net double-entry balance of (bucket, sku_id); 0 when untouched."""
        return self._balances.get((bucket, sku_id), 0)

    def _replay_balance(self, bucket: str, sku_id: str) -> int:
        """Balance of (bucket, sku_id) replayed from the append-only ledger."""
        total = 0
        for movement in self._movements:
            if movement["sku_id"] != sku_id:
                continue
            if movement["from_bucket"] == bucket:
                total -= movement["quantity_each"]
            if movement["to_bucket"] == bucket:
                total += movement["quantity_each"]
        return total

    def _is_frozen(self, dc_id: str, sku_id: str) -> bool:
        return (dc_id, sku_id) in self._frozen

    def _next_movement_id(self, prefix: str) -> str:
        while True:
            self._auto_movement_counter += 1
            candidate = f"{prefix}#{self._auto_movement_counter}"
            if candidate not in self._movement_ids:
                return candidate

    def _record_movement(
        self,
        movement_id: str,
        from_bucket: str,
        to_bucket: str,
        sku_id: str,
        quantity_each: int,
    ) -> Dict[str, Any]:
        movement = {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }
        # Append-only: existing movement records are never modified or removed.
        self._movements.append(movement)
        self._movement_ids.add(movement_id)
        # Keep derived balances in sync (double-entry).
        if from_bucket != to_bucket:
            source_key = (from_bucket, sku_id)
            target_key = (to_bucket, sku_id)
            self._balances[source_key] = (
                self._balances.get(source_key, 0) - quantity_each
            )
            self._balances[target_key] = (
                self._balances.get(target_key, 0) + quantity_each
            )
        return movement

    # ==================================================================
    # Part 1 - Core domain setup & UOM conversion
    # ==================================================================

    def _op_register_supplier(self, request: Dict[str, Any]) -> Dict[str, Any]:
        supplier_id = _nonempty_str(request, "supplier_id")
        name = _nonempty_str(request, "name")
        if supplier_id in self._suppliers:
            raise OperationError("DUPLICATE_ID", f"supplier_id {supplier_id!r} already exists")
        entity = {"supplier_id": supplier_id, "name": name}
        self._suppliers[supplier_id] = entity
        return _clone(entity)

    def _op_register_dc(self, request: Dict[str, Any]) -> Dict[str, Any]:
        dc_id = _nonempty_str(request, "dc_id")
        name = _nonempty_str(request, "name")
        region = _nonempty_str(request, "region")
        if dc_id in self._dcs:
            raise OperationError("DUPLICATE_ID", f"dc_id {dc_id!r} already exists")
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self._dcs[dc_id] = entity
        return _clone(entity)

    def _op_register_store(self, request: Dict[str, Any]) -> Dict[str, Any]:
        store_id = _nonempty_str(request, "store_id")
        name = _nonempty_str(request, "name")
        tier = _nonempty_str(request, "tier")
        if tier not in VALID_TIERS:
            raise OperationError(
                "VALIDATION_ERROR",
                f"'tier' must be one of {', '.join(VALID_TIERS)}",
            )
        credit_limit = _strict_int(request, "credit_limit", non_negative=True)
        if store_id in self._stores:
            raise OperationError("DUPLICATE_ID", f"store_id {store_id!r} already exists")
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self._stores[store_id] = entity
        self._store_credit_used[store_id] = 0
        return _clone(entity)

    def _op_register_sku(self, request: Dict[str, Any]) -> Dict[str, Any]:
        sku_id = _nonempty_str(request, "sku_id")
        name = _nonempty_str(request, "name")
        supplier_id = _nonempty_str(request, "supplier_id")
        units_per_case = _strict_int(request, "units_per_case", positive=True)
        cases_per_pallet = _strict_int(request, "cases_per_pallet", positive=True)
        if sku_id in self._skus:
            raise OperationError("DUPLICATE_ID", f"sku_id {sku_id!r} already exists")
        self._require_supplier(supplier_id)
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._skus[sku_id] = entity
        return _clone(entity)

    def _op_convert_uom(self, request: Dict[str, Any]) -> Dict[str, Any]:
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        unit = _unit(request)
        quantity = _strict_int(request, "quantity", positive=True)
        quantity_each = self._to_each(sku, quantity, unit)
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    def _op_get_entity(self, request: Dict[str, Any]) -> Dict[str, Any]:
        entity_type = _nonempty_str(request, "entity_type")
        if entity_type not in ENTITY_TYPES:
            raise OperationError(
                "VALIDATION_ERROR",
                f"'entity_type' must be one of {', '.join(ENTITY_TYPES)}",
            )
        entity_id = _nonempty_str(request, "id")
        stores = {
            "supplier": self._suppliers,
            "dc": self._dcs,
            "store": self._stores,
            "sku": self._skus,
        }
        entity = stores[entity_type].get(entity_id)
        if entity is None:
            raise OperationError(
                "NOT_FOUND", f"unknown {entity_type} id {entity_id!r}"
            )
        return _clone(entity)

    # ==================================================================
    # Part 2 - Append-only stock ledger
    # ==================================================================

    def _movement_id_field(self, request: Dict[str, Any]) -> str:
        movement_id = _nonempty_str(request, "movement_id")
        if movement_id in self._movement_ids:
            raise OperationError(
                "DUPLICATE_ID", f"movement_id {movement_id!r} already exists"
            )
        return movement_id

    def _op_stock_in(self, request: Dict[str, Any]) -> Dict[str, Any]:
        movement_id = self._movement_id_field(request)
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        quantity_each = self._to_each(sku, quantity, unit)

        from_bucket = EXTERNAL_VENDOR
        to_bucket = dc_available_bucket(dc_id)
        self._record_movement(
            movement_id, from_bucket, to_bucket, sku_id, quantity_each
        )
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def _op_stock_out(self, request: Dict[str, Any]) -> Dict[str, Any]:
        movement_id = self._movement_id_field(request)
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        quantity_each = self._to_each(sku, quantity, unit)

        from_bucket = dc_available_bucket(dc_id)
        to_bucket = OUTBOUND_CONSUMED
        available = self._balance(from_bucket, sku_id)
        if available - quantity_each < 0:
            raise OperationError(
                "INSUFFICIENT_STOCK",
                f"bucket {from_bucket!r} for sku {sku_id!r} has {available} each, "
                f"cannot remove {quantity_each}",
            )
        self._record_movement(
            movement_id, from_bucket, to_bucket, sku_id, quantity_each
        )
        return {
            "movement_id": movement_id,
            "from_bucket": from_bucket,
            "to_bucket": to_bucket,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
        }

    def _op_get_balance(self, request: Dict[str, Any]) -> Dict[str, Any]:
        bucket = _nonempty_str(request, "bucket")
        sku_id = _nonempty_str(request, "sku_id")
        self._require_sku(sku_id)
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "quantity_each": self._balance(bucket, sku_id),
        }

    def _op_export_ledger(self, request: Dict[str, Any]) -> Dict[str, Any]:
        return {"movements": _clone(self._movements)}

    # ==================================================================
    # Part 3 - Store replenishment PO submission
    # ==================================================================

    def _select_dc_by_affinity(
        self,
        store_id: str,
        order: List[str],
        aggregated: Mapping[str, int],
        allow_split: bool,
    ) -> str:
        """Pick a DC from the store affinity list (never returns a frozen one)."""
        priority = self._store_dc_affinity.get(store_id)
        if not priority:
            raise OperationError(
                "AFFINITY_NOT_CONFIGURED",
                f"store {store_id!r} has no dc_priority configured and 'dc_id' "
                f"was omitted",
            )

        if not allow_split:
            for dc_id in priority:
                if any(self._is_frozen(dc_id, sku_id) for sku_id in order):
                    continue
                bucket = dc_available_bucket(dc_id)
                if all(
                    self._balance(bucket, sku_id) >= aggregated[sku_id]
                    for sku_id in order
                ):
                    return dc_id
            raise OperationError(
                "NO_ELIGIBLE_DC",
                f"no DC in the affinity list of store {store_id!r} can fulfil the "
                f"order in full",
            )

        # allow_split: pick the non-frozen DC with the largest immediately
        # fulfilable total Each (ties broken by dc_priority order).
        best_dc: Optional[str] = None
        best_total = -1
        for dc_id in priority:
            if any(self._is_frozen(dc_id, sku_id) for sku_id in order):
                continue
            bucket = dc_available_bucket(dc_id)
            total_immediate = 0
            for sku_id in order:
                available = self._balance(bucket, sku_id)
                total_immediate += min(max(0, available), aggregated[sku_id])
            if total_immediate > best_total:
                best_total = total_immediate
                best_dc = dc_id
        if best_dc is None:
            raise OperationError(
                "NO_ELIGIBLE_DC",
                f"no non-frozen DC in the affinity list of store {store_id!r}",
            )
        return best_dc

    def _op_submit_po(self, request: Dict[str, Any]) -> Dict[str, Any]:
        po_id = _nonempty_str(request, "po_id")
        if po_id in self._pos:
            raise OperationError("DUPLICATE_ID", f"po_id {po_id!r} already exists")
        store_id = _nonempty_str(request, "store_id")
        store = self._require_store(store_id)
        unit_price = _strict_int(request, "unit_price", non_negative=True)
        allow_split = _optional_strict_bool(request, "allow_split", default=False)

        lines = request.get("lines", _MISSING)
        if lines is _MISSING:
            raise OperationError("VALIDATION_ERROR", "missing required field 'lines'")
        if not isinstance(lines, list) or len(lines) == 0:
            raise OperationError("VALIDATION_ERROR", "'lines' must be a non-empty list")

        # Aggregate repeated SKUs, preserving first-seen order.
        order: List[str] = []
        aggregated: Dict[str, int] = {}
        for index, line in enumerate(lines):
            if not isinstance(line, dict):
                raise OperationError(
                    "VALIDATION_ERROR", f"line {index} must be a dict"
                )
            sku_id = _nonempty_str(line, "sku_id", label=f"lines[{index}].sku_id")
            sku = self._require_sku(sku_id)
            quantity = _strict_int(
                line, "quantity", label=f"lines[{index}].quantity", positive=True
            )
            unit = _unit(line, label=f"lines[{index}].unit")
            quantity_each = self._to_each(sku, quantity, unit)
            if sku_id not in aggregated:
                aggregated[sku_id] = 0
                order.append(sku_id)
            aggregated[sku_id] += quantity_each

        aggregated_lines = [
            {"sku_id": sku_id, "quantity_each": aggregated[sku_id]}
            for sku_id in order
        ]

        total_units = sum(aggregated[sku_id] for sku_id in order)
        total_cost = total_units * unit_price

        # Credit invariant (full requested order value; checked before any
        # state mutation).
        credit_used = self._store_credit_used.get(store_id, 0)
        credit_limit = store["credit_limit"]
        if credit_used + total_cost > credit_limit:
            raise OperationError(
                "CREDIT_LIMIT_EXCEEDED",
                f"store {store_id!r} credit limit {credit_limit} exceeded: "
                f"used {credit_used} + new {total_cost}",
            )

        # ---- Resolve the target DC -----------------------------------
        raw_dc = request.get("dc_id", None)
        if raw_dc is None:
            dc_id = self._select_dc_by_affinity(
                store_id, order, aggregated, allow_split
            )
        else:
            if not isinstance(raw_dc, str) or raw_dc.strip() == "":
                raise OperationError(
                    "VALIDATION_ERROR", "'dc_id' must be a non-empty string"
                )
            self._require_dc(raw_dc)
            dc_id = raw_dc

        # Frozen SKU-location guard: applies to every PO variant.
        for sku_id in order:
            if self._is_frozen(dc_id, sku_id):
                raise OperationError(
                    "LOCATION_FROZEN",
                    f"sku {sku_id!r} at DC {dc_id!r} is frozen pending reconciliation",
                )

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)

        if not allow_split:
            # All-or-nothing availability invariant across every SKU.
            for sku_id in order:
                available = self._balance(available_bucket, sku_id)
                if available < aggregated[sku_id]:
                    raise OperationError(
                        "INSUFFICIENT_STOCK",
                        f"DC {dc_id!r} has {available} each of {sku_id!r}, "
                        f"needs {aggregated[sku_id]}",
                    )

            # ---- All checks passed: apply atomically. ----------------
            for sku_id in order:
                movement_id = self._next_movement_id("PO")
                self._record_movement(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    sku_id,
                    aggregated[sku_id],
                )

            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "RESERVED",
                "total_cost": total_cost,
                "lines": aggregated_lines,
            }
            self._pos[po_id] = po
            self._store_credit_used[store_id] = credit_used + total_cost
            return _clone(po)

        # ---- allow_split is True: deterministic split / backorder -----
        immediate: List[Dict[str, Any]] = []
        backordered: List[Dict[str, Any]] = []
        for sku_id in order:
            available = self._balance(available_bucket, sku_id)
            immediate_each = min(max(0, available), aggregated[sku_id])
            shortfall = aggregated[sku_id] - immediate_each
            if immediate_each > 0:
                immediate.append({"sku_id": sku_id, "quantity_each": immediate_each})
            if shortfall > 0:
                backordered.append({"sku_id": sku_id, "quantity_each": shortfall})

        immediate_each_total = sum(line["quantity_each"] for line in immediate)
        backorder_each_total = sum(line["quantity_each"] for line in backordered)
        immediate_cost = immediate_each_total * unit_price
        backorder_cost = backorder_each_total * unit_price

        # Full availability -> single RESERVED PO.
        if backorder_each_total == 0:
            for line in immediate:
                movement_id = self._next_movement_id("PO")
                self._record_movement(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    line["sku_id"],
                    line["quantity_each"],
                )
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "RESERVED",
                "total_cost": total_cost,
                "lines": aggregated_lines,
            }
            self._pos[po_id] = po
            self._store_credit_used[store_id] = credit_used + total_cost
            return _clone(po)

        # Zero availability -> single BACKORDERED PO (no ledger, no credit).
        if immediate_each_total == 0:
            po = {
                "po_id": po_id,
                "store_id": store_id,
                "dc_id": dc_id,
                "status": "BACKORDERED",
                "total_cost": 0,
                "lines": aggregated_lines,
            }
            self._pos[po_id] = po
            return _clone(po)

        # Partial availability -> SPLIT root with two deterministic children.
        child_a_id = f"{po_id}-A"
        child_b_id = f"{po_id}-B"
        for child_id in (child_a_id, child_b_id):
            if child_id in self._pos:
                raise OperationError(
                    "DUPLICATE_ID", f"po_id {child_id!r} already exists"
                )

        for line in immediate:
            movement_id = self._next_movement_id("PO")
            self._record_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                line["sku_id"],
                line["quantity_each"],
            )

        child_a = {
            "po_id": child_a_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": immediate_cost,
            "lines": immediate,
        }
        child_b = {
            "po_id": child_b_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "BACKORDERED",
            "total_cost": backorder_cost,
            "lines": backordered,
        }
        root = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "SPLIT",
            "total_cost": immediate_cost,
            "lines": aggregated_lines,
            "children": [child_a_id, child_b_id],
        }
        self._pos[child_a_id] = child_a
        self._pos[child_b_id] = child_b
        self._pos[po_id] = root
        self._store_credit_used[store_id] = credit_used + immediate_cost
        return _clone(root)

    def _op_get_po(self, request: Dict[str, Any]) -> Dict[str, Any]:
        po_id = _nonempty_str(request, "po_id")
        po = self._pos.get(po_id)
        if po is None:
            raise OperationError("NOT_FOUND", f"unknown po_id {po_id!r}")
        return _clone(po)

    # ==================================================================
    # Part 4 - Inbound supplier receiving
    # ==================================================================

    def _op_create_supplier_po(self, request: Dict[str, Any]) -> Dict[str, Any]:
        spo_id = _nonempty_str(request, "spo_id")
        if spo_id in self._supplier_pos:
            raise OperationError("DUPLICATE_ID", f"spo_id {spo_id!r} already exists")
        supplier_id = _nonempty_str(request, "supplier_id")
        self._require_supplier(supplier_id)
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        if sku["supplier_id"] != supplier_id:
            raise OperationError(
                "VALIDATION_ERROR",
                f"sku {sku_id!r} is supplied by {sku['supplier_id']!r}, "
                f"not {supplier_id!r}",
            )
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        ordered_each = self._to_each(sku, quantity, unit)

        spo = {
            "spo_id": spo_id,
            "supplier_id": supplier_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "ordered_each": ordered_each,
            "received_each": 0,
            "status": "CREATED",
        }
        self._supplier_pos[spo_id] = spo
        return _clone(spo)

    def _op_acknowledge_supplier_po(self, request: Dict[str, Any]) -> Dict[str, Any]:
        spo_id = _nonempty_str(request, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise OperationError("NOT_FOUND", f"unknown spo_id {spo_id!r}")
        if spo["status"] != "CREATED":
            raise OperationError(
                "INVALID_STATE",
                f"supplier PO {spo_id!r} cannot be acknowledged from "
                f"status {spo['status']!r}",
            )
        spo["status"] = "ACKNOWLEDGED"
        return _clone(spo)

    def _op_receive_supplier_goods(self, request: Dict[str, Any]) -> Dict[str, Any]:
        grn_id = _nonempty_str(request, "grn_id")
        if grn_id in self._grn_ids:
            raise OperationError("DUPLICATE_ID", f"grn_id {grn_id!r} already exists")
        spo_id = _nonempty_str(request, "spo_id")
        spo = self._supplier_pos.get(spo_id)
        if spo is None:
            raise OperationError("NOT_FOUND", f"unknown spo_id {spo_id!r}")
        if spo["status"] not in ("ACKNOWLEDGED", "PARTIALLY_RECEIVED"):
            raise OperationError(
                "INVALID_STATE",
                f"supplier PO {spo_id!r} cannot receive goods from "
                f"status {spo['status']!r}",
            )
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        sku = self._require_sku(spo["sku_id"])
        quantity_each = self._to_each(sku, quantity, unit)

        total_received = spo["received_each"] + quantity_each
        if total_received > spo["ordered_each"]:
            raise OperationError(
                "OVER_RECEIPT",
                f"receiving {quantity_each} would bring total to {total_received}, "
                f"exceeding ordered {spo['ordered_each']}",
            )

        # ---- Checks passed: apply atomically. ------------------------
        dc_id = spo["dc_id"]
        movement_id = self._next_movement_id("GRN")
        self._record_movement(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available_bucket(dc_id),
            spo["sku_id"],
            quantity_each,
        )
        spo["received_each"] = total_received
        spo["status"] = (
            "RECEIVED" if total_received == spo["ordered_each"] else "PARTIALLY_RECEIVED"
        )
        self._grn_ids.add(grn_id)
        return {
            "grn_id": grn_id,
            "spo_id": spo_id,
            "dc_id": dc_id,
            "sku_id": spo["sku_id"],
            "received_each": quantity_each,
            "total_received_each": spo["received_each"],
            "status": spo["status"],
        }

    # ==================================================================
    # Part 5 - WMS dispatch ingestion
    # ==================================================================

    def _op_ingest_wms_dispatch(self, request: Dict[str, Any]) -> Dict[str, Any]:
        event_id = _nonempty_str(request, "event_id")
        idempotency_key = _nonempty_str(request, "idempotency_key")
        po_id = _nonempty_str(request, "po_id")
        shipment_id = _nonempty_str(request, "shipment_id")

        # Idempotent replay: return the exact original success response.
        original = self._dispatch_by_event.get(event_id)
        if original is None:
            original = self._dispatch_by_key.get(idempotency_key)
        if original is not None:
            return _clone(original)

        po = self._pos.get(po_id)
        if po is None:
            raise OperationError("NOT_FOUND", f"unknown po_id {po_id!r}")

        status = po["status"]

        if status == "RECEIPT_PENDING_DISPATCH":
            # Out-of-order: the store receipt arrived before this dispatch, so
            # both ledger legs (reserve -> transit -> store) run right now.
            pending_shipment = self._pending_receipt_shipments.get(po_id)
            if pending_shipment is None or shipment_id != pending_shipment:
                raise OperationError(
                    "SHIPMENT_MISMATCH",
                    f"dispatch shipment_id {shipment_id!r} does not match the "
                    f"pending receipt shipment_id {pending_shipment!r} for PO "
                    f"{po_id!r}",
                )

            dc_id = po["dc_id"]
            reserved_bucket = dc_reserved_bucket(dc_id)
            store_bucket = store_on_hand_bucket(po["store_id"])
            total_dispatched = 0
            for line in po["lines"]:
                quantity_each = line["quantity_each"]
                movement_id = self._next_movement_id("WMS")
                self._record_movement(
                    movement_id,
                    reserved_bucket,
                    IN_TRANSIT,
                    line["sku_id"],
                    quantity_each,
                )
                movement_id = self._next_movement_id("WMS")
                self._record_movement(
                    movement_id,
                    IN_TRANSIT,
                    store_bucket,
                    line["sku_id"],
                    quantity_each,
                )
                total_dispatched += quantity_each

            po["status"] = "DELIVERED"
            self._pending_receipt_shipments.pop(po_id, None)
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "dc_id": dc_id,
                "status": "DELIVERED",
                "total_dispatched_each": total_dispatched,
            }
            self._dispatch_by_event[event_id] = _clone(data)
            self._dispatch_by_key[idempotency_key] = _clone(data)
            return _clone(data)

        if status != "RESERVED":
            raise OperationError(
                "INVALID_STATE",
                f"PO {po_id!r} cannot be dispatched from status {status!r}",
            )

        dc_id = po["dc_id"]
        reserved_bucket = dc_reserved_bucket(dc_id)
        total_dispatched = 0
        for line in po["lines"]:
            movement_id = self._next_movement_id("WMS")
            self._record_movement(
                movement_id,
                reserved_bucket,
                IN_TRANSIT,
                line["sku_id"],
                line["quantity_each"],
            )
            total_dispatched += line["quantity_each"]

        po["status"] = "DISPATCHED"
        self._dispatch_shipments[po_id] = shipment_id
        data = {
            "event_id": event_id,
            "idempotency_key": idempotency_key,
            "po_id": po_id,
            "shipment_id": shipment_id,
            "dc_id": dc_id,
            "status": "DISPATCHED",
            "total_dispatched_each": total_dispatched,
        }
        self._dispatch_by_event[event_id] = _clone(data)
        self._dispatch_by_key[idempotency_key] = _clone(data)
        return _clone(data)

    # ==================================================================
    # Part 12 - Out-of-order store receipt ingestion
    # ==================================================================

    def _op_ingest_store_receipt(self, request: Dict[str, Any]) -> Dict[str, Any]:
        event_id = _nonempty_str(request, "event_id")
        idempotency_key = _nonempty_str(request, "idempotency_key")
        po_id = _nonempty_str(request, "po_id")
        shipment_id = _nonempty_str(request, "shipment_id")

        # Idempotency first: replay the exact original success response.
        original = self._receipt_by_event.get(event_id)
        if original is None:
            original = self._receipt_by_key.get(idempotency_key)
        if original is not None:
            return _clone(original)

        po = self._pos.get(po_id)
        if po is None:
            raise OperationError("NOT_FOUND", f"unknown po_id {po_id!r}")

        status = po["status"]
        store_id = po["store_id"]
        ordered_each = sum(line["quantity_each"] for line in po["lines"])

        if status == "DISPATCHED":
            # Normal order: the dispatch already moved the stock into transit.
            dispatched_shipment = self._dispatch_shipments.get(po_id)
            if dispatched_shipment is None or shipment_id != dispatched_shipment:
                raise OperationError(
                    "SHIPMENT_MISMATCH",
                    f"receipt shipment_id {shipment_id!r} does not match the "
                    f"dispatched shipment_id {dispatched_shipment!r} for PO "
                    f"{po_id!r}",
                )

            store_bucket = store_on_hand_bucket(store_id)
            total_received = 0
            for line in po["lines"]:
                quantity_each = line["quantity_each"]
                movement_id = self._next_movement_id("RECEIPT")
                self._record_movement(
                    movement_id,
                    IN_TRANSIT,
                    store_bucket,
                    line["sku_id"],
                    quantity_each,
                )
                total_received += quantity_each

            po["status"] = "DELIVERED"
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": "DELIVERED",
                "total_received_each": total_received,
                "anomaly": None,
            }
            self._receipt_by_event[event_id] = _clone(data)
            self._receipt_by_key[idempotency_key] = _clone(data)
            return _clone(data)

        if status == "RESERVED":
            # Out of order: defer every ledger leg until the dispatch lands so
            # that IN_TRANSIT can never go negative.
            po["status"] = "RECEIPT_PENDING_DISPATCH"
            self._pending_receipt_shipments[po_id] = shipment_id
            data = {
                "event_id": event_id,
                "idempotency_key": idempotency_key,
                "po_id": po_id,
                "shipment_id": shipment_id,
                "store_id": store_id,
                "status": "RECEIPT_PENDING_DISPATCH",
                "total_received_each": ordered_each,
                "anomaly": "OUT_OF_ORDER_RECEIPT",
            }
            self._receipt_by_event[event_id] = _clone(data)
            self._receipt_by_key[idempotency_key] = _clone(data)
            return _clone(data)

        raise OperationError(
            "INVALID_STATE",
            f"PO {po_id!r} cannot receive a store receipt from status {status!r}",
        )

    # ==================================================================
    # Part 13 - Store receipt discrepancies & reverse logistics (RMA)
    # ==================================================================

    def _op_record_store_discrepancy_receipt(
        self, request: Dict[str, Any]
    ) -> Dict[str, Any]:
        receipt_id = _nonempty_str(request, "receipt_id")
        if receipt_id in self._discrepancy_receipt_ids:
            raise OperationError(
                "DUPLICATE_ID", f"receipt_id {receipt_id!r} already exists"
            )
        po_id = _nonempty_str(request, "po_id")
        sku_id = _nonempty_str(request, "sku_id")
        good_each = _strict_int(request, "good_each", non_negative=True)
        damaged_each = _strict_int(request, "damaged_each", non_negative=True)

        po = self._pos.get(po_id)
        if po is None:
            raise OperationError("NOT_FOUND", f"unknown po_id {po_id!r}")
        if po["status"] != "DISPATCHED":
            raise OperationError(
                "INVALID_STATE",
                f"PO {po_id!r} cannot record a discrepancy receipt from status "
                f"{po['status']!r}",
            )

        shipped_each: Optional[int] = None
        for line in po["lines"]:
            if line["sku_id"] == sku_id:
                shipped_each = line["quantity_each"]
                break
        if shipped_each is None:
            raise OperationError(
                "NOT_FOUND",
                f"PO {po_id!r} has no line for sku_id {sku_id!r}",
            )

        if good_each + damaged_each > shipped_each:
            raise OperationError(
                "VALIDATION_ERROR",
                f"good_each ({good_each}) + damaged_each ({damaged_each}) exceeds "
                f"the shipped quantity ({shipped_each})",
            )

        short_each = shipped_each - good_each - damaged_each
        loss_each = damaged_each + short_each

        store_id = po["store_id"]
        store_bucket = store_on_hand_bucket(store_id)
        if good_each > 0:
            movement_id = self._next_movement_id("RECEIPT")
            self._record_movement(
                movement_id, IN_TRANSIT, store_bucket, sku_id, good_each
            )
        if loss_each > 0:
            movement_id = self._next_movement_id("RECEIPT")
            self._record_movement(
                movement_id, IN_TRANSIT, LOSS_UNSELLABLE, sku_id, loss_each
            )

        status = (
            "DELIVERED_WITH_DISCREPANCY" if loss_each > 0 else "DELIVERED"
        )
        po["status"] = status
        self._discrepancy_receipt_ids.add(receipt_id)
        return {
            "receipt_id": receipt_id,
            "po_id": po_id,
            "store_id": store_id,
            "sku_id": sku_id,
            "shipped_each": shipped_each,
            "good_each": good_each,
            "damaged_each": damaged_each,
            "short_each": short_each,
            "status": status,
        }

    def _op_create_rma(self, request: Dict[str, Any]) -> Dict[str, Any]:
        rma_id = _nonempty_str(request, "rma_id")
        if rma_id in self._rmas:
            raise OperationError("DUPLICATE_ID", f"rma_id {rma_id!r} already exists")
        store_id = _nonempty_str(request, "store_id")
        self._require_store(store_id)
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        unit_credit = _strict_int(request, "unit_credit", non_negative=True)
        reason = _nonempty_str(request, "reason")
        quantity_each = self._to_each(sku, quantity, unit)

        store_bucket = store_on_hand_bucket(store_id)
        on_hand = self._balance(store_bucket, sku_id)
        if on_hand < quantity_each:
            raise OperationError(
                "INSUFFICIENT_STOCK",
                f"bucket {store_bucket!r} for sku {sku_id!r} has {on_hand} each, "
                f"cannot return {quantity_each}",
            )

        total_credit = quantity_each * unit_credit
        quarantine_bucket = dc_quarantine_bucket(dc_id)
        movement_id = self._next_movement_id("RMA")
        self._record_movement(
            movement_id, store_bucket, quarantine_bucket, sku_id, quantity_each
        )

        rma = {
            "rma_id": rma_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "total_credit": total_credit,
            "reason": reason,
            "status": "IN_QUARANTINE",
        }
        self._rmas[rma_id] = rma
        return _clone(rma)

    def _op_dispose_rma(self, request: Dict[str, Any]) -> Dict[str, Any]:
        rma_id = _nonempty_str(request, "rma_id")
        disposition = _nonempty_str(request, "disposition")
        if disposition not in ("RESTOCK", "RETURN_TO_VENDOR"):
            raise OperationError(
                "VALIDATION_ERROR",
                "'disposition' must be one of RESTOCK, RETURN_TO_VENDOR",
            )

        rma = self._rmas.get(rma_id)
        if rma is None:
            raise OperationError("NOT_FOUND", f"unknown rma_id {rma_id!r}")
        if rma["status"] != "IN_QUARANTINE":
            raise OperationError(
                "INVALID_STATE",
                f"RMA {rma_id!r} cannot be disposed from status {rma['status']!r}",
            )

        dc_id = rma["dc_id"]
        sku_id = rma["sku_id"]
        quantity_each = rma["quantity_each"]
        quarantine_bucket = dc_quarantine_bucket(dc_id)

        if disposition == "RESTOCK":
            if self._is_frozen(dc_id, sku_id):
                raise OperationError(
                    "LOCATION_FROZEN",
                    f"sku {sku_id!r} at DC {dc_id!r} is frozen pending "
                    f"reconciliation",
                )
            movement_id = self._next_movement_id("RMA")
            self._record_movement(
                movement_id,
                quarantine_bucket,
                dc_available_bucket(dc_id),
                sku_id,
                quantity_each,
            )
            rma["status"] = "RESTOCKED"
        else:
            sku = self._require_sku(sku_id)
            movement_id = self._next_movement_id("RMA")
            self._record_movement(
                movement_id,
                quarantine_bucket,
                vendor_credit_bucket(sku["supplier_id"]),
                sku_id,
                quantity_each,
            )
            rma["status"] = "RETURNED_TO_VENDOR"

        store_id = rma["store_id"]
        credit_used = self._store_credit_used.get(store_id, 0) - rma["total_credit"]
        if credit_used < 0:
            credit_used = 0
        self._store_credit_used[store_id] = credit_used

        data = _clone(rma)
        data["store_credit_used"] = credit_used
        return data

    # ==================================================================
    # Part 6 - Ledger reconciliation & drift handling
    # ==================================================================

    def _op_inject_balance_drift(self, request: Dict[str, Any]) -> Dict[str, Any]:
        bucket = _nonempty_str(request, "bucket")
        sku_id = _nonempty_str(request, "sku_id")
        self._require_sku(sku_id)
        delta_each = _strict_int(request, "delta_each")
        if delta_each == 0:
            raise OperationError(
                "VALIDATION_ERROR", "'delta_each' must be a non-zero integer"
            )
        key = (bucket, sku_id)
        # Materialized-only adjustment: no ledger movement is appended.
        materialized = self._balances.get(key, 0) + delta_each
        self._balances[key] = materialized
        return {
            "bucket": bucket,
            "sku_id": sku_id,
            "materialized_each": materialized,
        }

    def _op_reconcile_sku(self, request: Dict[str, Any]) -> Dict[str, Any]:
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        self._require_sku(sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_materialized = self._balance(available_bucket, sku_id)
        available_replayed = self._replay_balance(available_bucket, sku_id)
        reserved_materialized = self._balance(reserved_bucket, sku_id)
        reserved_replayed = self._replay_balance(reserved_bucket, sku_id)

        drift_detected = (
            available_materialized != available_replayed
            or reserved_materialized != reserved_replayed
        )
        if drift_detected:
            self._frozen.add((dc_id, sku_id))

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "drift_detected": drift_detected,
            "frozen": self._is_frozen(dc_id, sku_id),
            "available_materialized": available_materialized,
            "available_replayed": available_replayed,
            "reserved_materialized": reserved_materialized,
            "reserved_replayed": reserved_replayed,
        }

    def _op_rebuild_projection(self, request: Dict[str, Any]) -> Dict[str, Any]:
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        self._require_sku(sku_id)

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available_each = self._replay_balance(available_bucket, sku_id)
        reserved_each = self._replay_balance(reserved_bucket, sku_id)
        self._balances[(available_bucket, sku_id)] = available_each
        self._balances[(reserved_bucket, sku_id)] = reserved_each
        self._frozen.discard((dc_id, sku_id))
        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "frozen": False,
            "available_each": available_each,
            "reserved_each": reserved_each,
        }

    # ==================================================================
    # Part 7 - Multi-DC affinity routing
    # ==================================================================

    def _op_set_store_dc_affinity(self, request: Dict[str, Any]) -> Dict[str, Any]:
        store_id = _nonempty_str(request, "store_id")
        self._require_store(store_id)
        dc_priority = request.get("dc_priority", _MISSING)
        if dc_priority is _MISSING:
            raise OperationError(
                "VALIDATION_ERROR", "missing required field 'dc_priority'"
            )
        if not isinstance(dc_priority, list) or len(dc_priority) == 0:
            raise OperationError(
                "VALIDATION_ERROR", "'dc_priority' must be a non-empty list"
            )

        cleaned: List[str] = []
        seen: set = set()
        for index, dc_id in enumerate(dc_priority):
            if not isinstance(dc_id, str) or dc_id.strip() == "":
                raise OperationError(
                    "VALIDATION_ERROR",
                    f"'dc_priority[{index}]' must be a non-empty string",
                )
            if dc_id in seen:
                raise OperationError(
                    "VALIDATION_ERROR",
                    f"duplicate dc_id {dc_id!r} in 'dc_priority'",
                )
            self._require_dc(dc_id)
            seen.add(dc_id)
            cleaned.append(dc_id)

        self._store_dc_affinity[store_id] = cleaned
        return {"store_id": store_id, "dc_priority": list(cleaned)}

    # ==================================================================
    # Part 8 - Inter-DC stock transfers
    # ==================================================================

    def _op_initiate_dc_transfer(self, request: Dict[str, Any]) -> Dict[str, Any]:
        transfer_id = _nonempty_str(request, "transfer_id")
        if transfer_id in self._transfers:
            raise OperationError(
                "DUPLICATE_ID", f"transfer_id {transfer_id!r} already exists"
            )
        from_dc_id = _nonempty_str(request, "from_dc_id")
        to_dc_id = _nonempty_str(request, "to_dc_id")
        self._require_dc(from_dc_id)
        self._require_dc(to_dc_id)
        if from_dc_id == to_dc_id:
            raise OperationError(
                "VALIDATION_ERROR",
                "'from_dc_id' and 'to_dc_id' must be distinct",
            )
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        quantity_each = self._to_each(sku, quantity, unit)

        for dc_id in (from_dc_id, to_dc_id):
            if self._is_frozen(dc_id, sku_id):
                raise OperationError(
                    "LOCATION_FROZEN",
                    f"sku {sku_id!r} at DC {dc_id!r} is frozen pending reconciliation",
                )

        from_bucket = dc_available_bucket(from_dc_id)
        available = self._balance(from_bucket, sku_id)
        if available < quantity_each:
            raise OperationError(
                "INSUFFICIENT_STOCK",
                f"bucket {from_bucket!r} for sku {sku_id!r} has {available} each, "
                f"cannot transfer {quantity_each}",
            )

        movement_id = self._next_movement_id("TRANSFER")
        self._record_movement(
            movement_id,
            from_bucket,
            IN_TRANSIT_INTER_DC,
            sku_id,
            quantity_each,
        )

        transfer = {
            "transfer_id": transfer_id,
            "from_dc_id": from_dc_id,
            "to_dc_id": to_dc_id,
            "sku_id": sku_id,
            "quantity_each": quantity_each,
            "status": "IN_TRANSIT",
        }
        self._transfers[transfer_id] = transfer
        return _clone(transfer)

    def _op_complete_dc_transfer(self, request: Dict[str, Any]) -> Dict[str, Any]:
        transfer_id = _nonempty_str(request, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise OperationError("NOT_FOUND", f"unknown transfer_id {transfer_id!r}")
        if transfer["status"] != "IN_TRANSIT":
            raise OperationError(
                "INVALID_STATE",
                f"transfer {transfer_id!r} cannot be completed from status "
                f"{transfer['status']!r}",
            )
        to_dc_id = transfer["to_dc_id"]
        sku_id = transfer["sku_id"]
        if self._is_frozen(to_dc_id, sku_id):
            raise OperationError(
                "LOCATION_FROZEN",
                f"sku {sku_id!r} at DC {to_dc_id!r} is frozen pending reconciliation",
            )

        movement_id = self._next_movement_id("TRANSFER")
        self._record_movement(
            movement_id,
            IN_TRANSIT_INTER_DC,
            dc_available_bucket(to_dc_id),
            sku_id,
            transfer["quantity_each"],
        )
        transfer["status"] = "COMPLETED"
        return _clone(transfer)

    def _op_get_transfer(self, request: Dict[str, Any]) -> Dict[str, Any]:
        transfer_id = _nonempty_str(request, "transfer_id")
        transfer = self._transfers.get(transfer_id)
        if transfer is None:
            raise OperationError("NOT_FOUND", f"unknown transfer_id {transfer_id!r}")
        return _clone(transfer)

    # ==================================================================
    # Part 9 - Priority fair-share allocation
    # ==================================================================

    def _op_allocate_fair_share(self, request: Dict[str, Any]) -> Dict[str, Any]:
        allocation_id = _nonempty_str(request, "allocation_id")
        if allocation_id in self._allocations:
            raise OperationError(
                "DUPLICATE_ID", f"allocation_id {allocation_id!r} already exists"
            )
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        if self._is_frozen(dc_id, sku_id):
            raise OperationError(
                "LOCATION_FROZEN",
                f"sku {sku_id!r} at DC {dc_id!r} is frozen pending reconciliation",
            )

        raw_requests = request.get("requests", _MISSING)
        if raw_requests is _MISSING:
            raise OperationError("VALIDATION_ERROR", "missing required field 'requests'")
        if not isinstance(raw_requests, list) or len(raw_requests) == 0:
            raise OperationError(
                "VALIDATION_ERROR", "'requests' must be a non-empty list"
            )

        parsed: List[Dict[str, Any]] = []
        seen_stores: set = set()
        for index, entry in enumerate(raw_requests):
            if not isinstance(entry, dict):
                raise OperationError(
                    "VALIDATION_ERROR", f"requests[{index}] must be a dict"
                )
            store_id = _nonempty_str(
                entry, "store_id", label=f"requests[{index}].store_id"
            )
            store = self._require_store(store_id)
            if store_id in seen_stores:
                raise OperationError(
                    "VALIDATION_ERROR",
                    f"duplicate store_id {store_id!r} in 'requests'",
                )
            seen_stores.add(store_id)
            quantity = _strict_int(
                entry,
                "quantity",
                label=f"requests[{index}].quantity",
                positive=True,
            )
            unit = _unit(entry, label=f"requests[{index}].unit")
            requested_each = self._to_each(sku, quantity, unit)
            parsed.append(
                {
                    "store_id": store_id,
                    "tier": store["tier"],
                    "requested_each": requested_each,
                }
            )

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        available = self._balance(available_bucket, sku_id)
        total_requested = sum(item["requested_each"] for item in parsed)

        count = len(parsed)
        if total_requested <= available:
            allocated = [item["requested_each"] for item in parsed]
        else:
            pool = available if available > 0 else 0
            weights = [TIER_WEIGHTS[item["tier"]] for item in parsed]
            need = [item["requested_each"] for item in parsed]
            allocated = [0] * count

            # Iterative whole-Each weighted proportional rounds.
            while pool > 0:
                active = [i for i in range(count) if need[i] > 0]
                if not active:
                    break
                weight_sum = sum(weights[i] for i in active)
                granted = 0
                for i in active:
                    share = (pool * weights[i]) // weight_sum
                    take = share if share < need[i] else need[i]
                    if take > 0:
                        allocated[i] += take
                        need[i] -= take
                        granted += take
                if granted == 0:
                    break
                pool -= granted

            # Leftover single Each -> highest tier, then lowest store_id.
            while pool > 0:
                candidates = [i for i in range(count) if need[i] > 0]
                if not candidates:
                    break
                candidates.sort(
                    key=lambda i: (-weights[i], parsed[i]["store_id"])
                )
                for i in candidates:
                    if pool <= 0:
                        break
                    allocated[i] += 1
                    need[i] -= 1
                    pool -= 1

        total_allocated = sum(allocated)
        for index, item in enumerate(parsed):
            amount = allocated[index]
            if amount > 0:
                movement_id = self._next_movement_id("ALLOC")
                self._record_movement(
                    movement_id,
                    available_bucket,
                    reserved_bucket,
                    sku_id,
                    amount,
                )

        data = {
            "allocation_id": allocation_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "total_allocated_each": total_allocated,
            "allocations": [
                {
                    "store_id": item["store_id"],
                    "tier": item["tier"],
                    "requested_each": item["requested_each"],
                    "allocated_each": allocated[index],
                }
                for index, item in enumerate(parsed)
            ],
        }
        self._allocations[allocation_id] = _clone(data)
        return data

    # ==================================================================
    # Part 10 - Batch & FEFO lot management
    # ==================================================================

    def _lots_at(self, dc_id: str, sku_id: str) -> List[Dict[str, Any]]:
        """All lots tracked for the (dc_id, sku_id) location."""
        return [
            lot
            for lot in self._lots.values()
            if lot["dc_id"] == dc_id and lot["sku_id"] == sku_id
        ]

    @staticmethod
    def _fefo_key(lot: Mapping[str, Any]) -> Tuple[str, str]:
        return (lot["expiry_date"], lot["lot_id"])

    def _op_receive_lot(self, request: Dict[str, Any]) -> Dict[str, Any]:
        lot_id = _nonempty_str(request, "lot_id")
        if lot_id in self._lots:
            raise OperationError("DUPLICATE_ID", f"lot_id {lot_id!r} already exists")
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        expiry_date = _strict_date(request, "expiry_date")
        if self._is_frozen(dc_id, sku_id):
            raise OperationError(
                "LOCATION_FROZEN",
                f"sku {sku_id!r} at DC {dc_id!r} is frozen pending reconciliation",
            )
        quantity_each = self._to_each(sku, quantity, unit)

        # ---- Checks passed: apply atomically. ------------------------
        movement_id = self._next_movement_id("LOT")
        self._record_movement(
            movement_id,
            EXTERNAL_VENDOR,
            dc_available_bucket(dc_id),
            sku_id,
            quantity_each,
        )
        lot = {
            "lot_id": lot_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "expiry_date": expiry_date,
            "available_each": quantity_each,
            "reserved_each": 0,
            "expired_each": 0,
        }
        self._lots[lot_id] = lot
        return _clone(lot)

    def _op_reserve_fefo_po(self, request: Dict[str, Any]) -> Dict[str, Any]:
        po_id = _nonempty_str(request, "po_id")
        if po_id in self._pos:
            raise OperationError("DUPLICATE_ID", f"po_id {po_id!r} already exists")
        store_id = _nonempty_str(request, "store_id")
        store = self._require_store(store_id)
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        sku = self._require_sku(sku_id)
        quantity = _strict_int(request, "quantity", positive=True)
        unit = _unit(request)
        unit_price = _strict_int(request, "unit_price", non_negative=True)
        as_of_date = _strict_date(request, "as_of_date")
        quantity_each = self._to_each(sku, quantity, unit)

        if self._is_frozen(dc_id, sku_id):
            raise OperationError(
                "LOCATION_FROZEN",
                f"sku {sku_id!r} at DC {dc_id!r} is frozen pending reconciliation",
            )

        # ---- Credit invariant (checked before any mutation) ----------
        total_cost = quantity_each * unit_price
        credit_used = self._store_credit_used.get(store_id, 0)
        credit_limit = store["credit_limit"]
        if credit_used + total_cost > credit_limit:
            raise OperationError(
                "CREDIT_LIMIT_EXCEEDED",
                f"store {store_id!r} credit limit {credit_limit} exceeded: "
                f"used {credit_used} + new {total_cost}",
            )

        # ---- Lot invariant: eligible (non-expired) lots only, FEFO ----
        eligible = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["available_each"] > 0 and lot["expiry_date"] > as_of_date
        ]
        eligible.sort(key=self._fefo_key)
        eligible_total = sum(lot["available_each"] for lot in eligible)
        if eligible_total < quantity_each:
            raise OperationError(
                "INSUFFICIENT_STOCK",
                f"DC {dc_id!r} has {eligible_total} eligible each of {sku_id!r} "
                f"as of {as_of_date}, needs {quantity_each}",
            )

        # ---- Checks passed: apply atomically. ------------------------
        allocations: List[Dict[str, Any]] = []
        remaining = quantity_each
        for lot in eligible:
            if remaining <= 0:
                break
            take = lot["available_each"]
            if take > remaining:
                take = remaining
            if take <= 0:
                continue
            allocations.append({"lot": lot, "quantity_each": take})
            remaining -= take

        available_bucket = dc_available_bucket(dc_id)
        reserved_bucket = dc_reserved_bucket(dc_id)
        for entry in allocations:
            lot = entry["lot"]
            amount = entry["quantity_each"]
            lot["available_each"] -= amount
            lot["reserved_each"] += amount
            movement_id = self._next_movement_id("FEFO")
            self._record_movement(
                movement_id,
                available_bucket,
                reserved_bucket,
                sku_id,
                amount,
            )

        po = {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "lines": [{"sku_id": sku_id, "quantity_each": quantity_each}],
        }
        self._pos[po_id] = po
        self._store_credit_used[store_id] = credit_used + total_cost
        return {
            "po_id": po_id,
            "store_id": store_id,
            "dc_id": dc_id,
            "sku_id": sku_id,
            "status": "RESERVED",
            "total_cost": total_cost,
            "quantity_each": quantity_each,
            "lot_allocations": [
                {
                    "lot_id": entry["lot"]["lot_id"],
                    "expiry_date": entry["lot"]["expiry_date"],
                    "quantity_each": entry["quantity_each"],
                }
                for entry in allocations
            ],
        }

    def _op_quarantine_expired_lots(self, request: Dict[str, Any]) -> Dict[str, Any]:
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        self._require_sku(sku_id)
        as_of_date = _strict_date(request, "as_of_date")

        expired = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["available_each"] > 0 and lot["expiry_date"] <= as_of_date
        ]
        expired.sort(key=lambda lot: lot["lot_id"])

        available_bucket = dc_available_bucket(dc_id)
        quarantined_total = 0
        lots_out: List[Dict[str, Any]] = []
        for lot in expired:
            amount = lot["available_each"]
            movement_id = self._next_movement_id("QUAR")
            self._record_movement(
                movement_id,
                available_bucket,
                LOSS_EXPIRED,
                sku_id,
                amount,
            )
            lot["available_each"] = 0
            lot["expired_each"] += amount
            quarantined_total += amount
            lots_out.append({"lot_id": lot["lot_id"], "quarantined_each": amount})

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "as_of_date": as_of_date,
            "quarantined_each": quarantined_total,
            "lots": lots_out,
        }

    # ==================================================================
    # Part 11 - Cross-echelon available-to-promise (ATP) query
    # ==================================================================

    def _op_get_atp(self, request: Dict[str, Any]) -> Dict[str, Any]:
        dc_id = _nonempty_str(request, "dc_id")
        self._require_dc(dc_id)
        sku_id = _nonempty_str(request, "sku_id")
        self._require_sku(sku_id)
        as_of_date = _strict_date(request, "as_of_date", required=False)

        # ---- Materialized ledger balances (no side effects) -----------
        available_each = self._balance(dc_available_bucket(dc_id), sku_id)
        reserved_each = self._balance(dc_reserved_bucket(dc_id), sku_id)

        # ---- Lot picture ---------------------------------------------
        lots = [
            lot
            for lot in self._lots_at(dc_id, sku_id)
            if lot["available_each"] > 0
        ]
        if as_of_date is not None:
            expired_remaining = sum(
                lot["available_each"]
                for lot in lots
                if lot["expiry_date"] <= as_of_date
            )
            available_each -= expired_remaining
            lots = [lot for lot in lots if lot["expiry_date"] > as_of_date]
        lots.sort(key=self._fefo_key)

        # ---- Inbound supplier POs ------------------------------------
        inbound_po_each = 0
        for spo in self._supplier_pos.values():
            if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
                continue
            if spo["status"] not in INBOUND_SUPPLIER_PO_STATUSES:
                continue
            inbound_po_each += spo["ordered_each"] - spo["received_each"]

        # ---- Inter-DC transfers heading to this DC -------------------
        in_transit_in_each = 0
        for transfer in self._transfers.values():
            if transfer["to_dc_id"] != dc_id or transfer["sku_id"] != sku_id:
                continue
            if transfer["status"] != "IN_TRANSIT":
                continue
            in_transit_in_each += transfer["quantity_each"]

        # ---- Backordered store POs (roots and children) --------------
        backordered_each = 0
        for po in self._pos.values():
            if po.get("dc_id") != dc_id or po.get("status") != "BACKORDERED":
                continue
            for line in po.get("lines", []):
                if line.get("sku_id") == sku_id:
                    backordered_each += line["quantity_each"]

        net_atp_each = (
            available_each + inbound_po_each + in_transit_in_each - backordered_each
        )

        return {
            "dc_id": dc_id,
            "sku_id": sku_id,
            "available_each": available_each,
            "reserved_each": reserved_each,
            "inbound_po_each": inbound_po_each,
            "in_transit_in_each": in_transit_in_each,
            "backordered_each": backordered_each,
            "net_atp_each": net_atp_each,
            "lots": [
                {
                    "lot_id": lot["lot_id"],
                    "expiry_date": lot["expiry_date"],
                    "available_each": lot["available_each"],
                }
                for lot in lots
            ],
        }


# --------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------

def create_system() -> RetailSystem:
    """Return a fresh, fully isolated system instance."""
    return RetailSystem()
