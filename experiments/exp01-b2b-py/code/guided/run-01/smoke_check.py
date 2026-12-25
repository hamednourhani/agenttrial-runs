"""Wiring smoke check: `python smoke_check.py` from the workspace root."""

from __future__ import annotations

from typing import Any

from b2b_retail import create_system

Check = tuple[str, dict[str, Any], bool]

MASTER_DATA_SETUP: list[dict[str, Any]] = [
    {"op": "register_supplier", "supplier_id": "SUP-1", "name": "Acme"},
    {"op": "register_dc", "dc_id": "DC-1", "name": "North DC", "region": "NORTH"},
    {
        "op": "register_store",
        "store_id": "ST-1",
        "name": "Flagship One",
        "tier": "FLAGSHIP",
        "credit_limit": 0,
    },
    {
        "op": "register_sku",
        "sku_id": "SKU-1",
        "name": "Widget",
        "supplier_id": "SUP-1",
        "units_per_case": 12,
        "cases_per_pallet": 40,
    },
]

MASTER_DATA_CHECKS: list[Check] = [
    ("convert_uom", {"op": "convert_uom", "sku_id": "SKU-1", "quantity": 2, "unit": "PALLET"}, True),
    ("get_entity", {"op": "get_entity", "entity_type": "sku", "id": "SKU-1"}, True),
    (
        "reject float quantity",
        {"op": "convert_uom", "sku_id": "SKU-1", "quantity": 2.0, "unit": "CASE"},
        False,
    ),
    ("reject duplicate supplier", {"op": "register_supplier", "supplier_id": "SUP-1", "name": "Acme"}, False),
    ("reject unknown op", {"op": "nope"}, False),
    ("reject non-dict request", "not-a-dict", False),  # type: ignore[dict-item]
]

LEDGER_CHECKS: list[Check] = [
    (
        "stock_in 2 CASE",
        {"op": "stock_in", "movement_id": "M-1", "dc_id": "DC-1", "sku_id": "SKU-1", "quantity": 2, "unit": "CASE"},
        True,
    ),
    (
        "reject duplicate movement_id",
        {"op": "stock_in", "movement_id": "M-1", "dc_id": "DC-1", "sku_id": "SKU-1", "quantity": 1, "unit": "EACH"},
        False,
    ),
    (
        "stock_out 5 EACH",
        {"op": "stock_out", "movement_id": "M-2", "dc_id": "DC-1", "sku_id": "SKU-1", "quantity": 5, "unit": "EACH"},
        True,
    ),
    (
        "reject overdraw",
        {"op": "stock_out", "movement_id": "M-3", "dc_id": "DC-1", "sku_id": "SKU-1", "quantity": 1000, "unit": "EACH"},
        False,
    ),
    (
        "reject float quantity",
        {"op": "stock_in", "movement_id": "M-4", "dc_id": "DC-1", "sku_id": "SKU-1", "quantity": 2.0, "unit": "EACH"},
        False,
    ),
    ("get_balance DC available", {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"}, True),
    ("get_balance untouched bucket", {"op": "get_balance", "bucket": "WITHOUT", "sku_id": "SKU-1"}, True),
    ("export_ledger", {"op": "export_ledger"}, True),
    ("get_movement_meta", {"op": "get_movement_meta", "movement_id": "M-1"}, True),
    ("reject unknown movement meta", {"op": "get_movement_meta", "movement_id": "M-404"}, False),
    ("trace_movement", {"op": "trace_movement", "movement_id": "M-1"}, True),
    ("reject unknown traced movement", {"op": "trace_movement", "movement_id": "M-404"}, False),
    (
        "get_balance_as_of",
        {"op": "get_balance_as_of", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "as_of_date": "2026-01-01"},
        True,
    ),
    (
        "reject malformed as_of_date",
        {"op": "get_balance_as_of", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "as_of_date": "2026-13-40"},
        False,
    ),
    (
        "reject as_of for unknown sku",
        {"op": "get_balance_as_of", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-404", "as_of_date": "2026-01-01"},
        False,
    ),
]


PO_CHECKS: list[Check] = [
    (
        "submit_po happy path",
        {
            "op": "submit_po",
            "po_id": "PO-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [
                {"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"},
                {"sku_id": "SKU-1", "quantity": 1, "unit": "CASE"},
            ],
        },
        True,
    ),
    ("get_po", {"op": "get_po", "po_id": "PO-1"}, True),
    (
        "reject duplicate po_id",
        {
            "op": "submit_po",
            "po_id": "PO-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject over-credit PO",
        {
            "op": "submit_po",
            "po_id": "PO-2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1000,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject PO exceeding DC availability",
        {
            "op": "submit_po",
            "po_id": "PO-3",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 0,
            "lines": [{"sku_id": "SKU-1", "quantity": 1000, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject float unit_price",
        {
            "op": "submit_po",
            "po_id": "PO-4",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 2.0,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject empty lines",
        {
            "op": "submit_po",
            "po_id": "PO-5",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [],
        },
        False,
    ),
    ("reject unknown PO", {"op": "get_po", "po_id": "PO-404"}, False),
    ("get_balance DC reserved", {"op": "get_balance", "bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1"}, True),
]

INBOUND_CHECKS: list[Check] = [
    (
        "create_supplier_po 2 CASE",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-1",
            "supplier_id": "SUP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "CASE",
        },
        True,
    ),
    (
        "reject duplicate spo_id",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-1",
            "supplier_id": "SUP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject supplier/SKU mismatch",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-X",
            "supplier_id": "SUP-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject float quantity on supplier PO",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-Y",
            "supplier_id": "SUP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 2.0,
            "unit": "CASE",
        },
        False,
    ),
    (
        "reject receipt before acknowledgment",
        {"op": "receive_supplier_goods", "grn_id": "GRN-0", "spo_id": "SPO-1", "quantity": 1, "unit": "CASE"},
        False,
    ),
    ("acknowledge_supplier_po", {"op": "acknowledge_supplier_po", "spo_id": "SPO-1"}, True),
    (
        "reject second acknowledgment",
        {"op": "acknowledge_supplier_po", "spo_id": "SPO-1"},
        False,
    ),
    (
        "receive 1 CASE (partial)",
        {"op": "receive_supplier_goods", "grn_id": "GRN-1", "spo_id": "SPO-1", "quantity": 1, "unit": "CASE"},
        True,
    ),
    (
        "reject over-receipt",
        {"op": "receive_supplier_goods", "grn_id": "GRN-2", "spo_id": "SPO-1", "quantity": 2, "unit": "CASE"},
        False,
    ),
    (
        "receive remaining 12 EACH (full)",
        {"op": "receive_supplier_goods", "grn_id": "GRN-3", "spo_id": "SPO-1", "quantity": 12, "unit": "EACH"},
        True,
    ),
    (
        "reject duplicate grn_id",
        {"op": "receive_supplier_goods", "grn_id": "GRN-1", "spo_id": "SPO-1", "quantity": 1, "unit": "EACH"},
        False,
    ),
    (
        "reject receipt on fully received PO",
        {"op": "receive_supplier_goods", "grn_id": "GRN-4", "spo_id": "SPO-1", "quantity": 1, "unit": "EACH"},
        False,
    ),
    ("reject unknown supplier PO", {"op": "acknowledge_supplier_po", "spo_id": "SPO-404"}, False),
    (
        "get_balance DC available after receipt",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        True,
    ),
]

DISPATCH_CHECKS: list[Check] = [
    (
        "ingest_wms_dispatch happy path",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "replay same event_id",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "reject a seen idempotency_key under a brand-new event_id",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-2",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a seen event_id under a brand-new idempotency_key",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-2",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a replay carrying a different shipment_id",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-9",
        },
        False,
    ),
    ("get_po after dispatch", {"op": "get_po", "po_id": "PO-1"}, True),
    (
        "reject dispatch of an already dispatched PO",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-3",
            "idempotency_key": "IDK-3",
            "po_id": "PO-1",
            "shipment_id": "SHP-2",
        },
        False,
    ),
    (
        "reject dispatch of unknown PO",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-4",
            "idempotency_key": "IDK-4",
            "po_id": "PO-404",
            "shipment_id": "SHP-2",
        },
        False,
    ),
    (
        "reject blank shipment_id",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-5",
            "idempotency_key": "IDK-5",
            "po_id": "PO-1",
            "shipment_id": "   ",
        },
        False,
    ),
    (
        "get_balance IN_TRANSIT",
        {"op": "get_balance", "bucket": "IN_TRANSIT", "sku_id": "SKU-1"},
        True,
    ),
]

STORE_RECEIPT_CHECKS: list[Check] = [
    (
        "dispatch the reserved PO (normal order)",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "reject a store receipt with the wrong shipment_id",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R0",
            "idempotency_key": "IDK-R0",
            "po_id": "PO-1",
            "shipment_id": "SHP-9",
        },
        False,
    ),
    (
        "accept a store receipt for the dispatched PO",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R1",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "replay the store receipt by event_id",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R1",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "reject a store receipt mixing a seen idempotency_key with a new event_id",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R2",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a new store receipt for a delivered PO",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R3",
            "idempotency_key": "IDK-R3",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a blank shipment_id on a store receipt",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R4",
            "idempotency_key": "IDK-R4",
            "po_id": "PO-1",
            "shipment_id": "  ",
        },
        False,
    ),
    (
        "reject a non-string event_id on a store receipt",
        {
            "op": "ingest_store_receipt",
            "event_id": 7,
            "idempotency_key": "IDK-R5",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
]

OUT_OF_ORDER_RECEIPT_CHECKS: list[Check] = [
    (
        "reject a store receipt for an unknown PO",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-O0",
            "idempotency_key": "IDK-O0",
            "po_id": "PO-404",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "store receipt before dispatch is held pending",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-O1",
            "idempotency_key": "IDK-O1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "reject a pending-receipt replay under a new event_id",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-O2",
            "idempotency_key": "IDK-O1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a second receipt while one is pending",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-O3",
            "idempotency_key": "IDK-O3",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a dispatch whose shipment_id differs from the pending receipt",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-O4",
            "idempotency_key": "IDK-O4",
            "po_id": "PO-1",
            "shipment_id": "SHP-9",
        },
        False,
    ),
    (
        "dispatch completes the pending receipt",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-O5",
            "idempotency_key": "IDK-O5",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        True,
    ),
    (
        "reject the completing dispatch replayed under a new event_id",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-O6",
            "idempotency_key": "IDK-O5",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "reject a new store receipt on the delivered PO",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-O7",
            "idempotency_key": "IDK-O7",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        False,
    ),
    (
        "get_balance IN_TRANSIT after out-of-order completion",
        {"op": "get_balance", "bucket": "IN_TRANSIT", "sku_id": "SKU-1"},
        True,
    ),
]

RECONCILIATION_CHECKS: list[Check] = [
    (
        "inject_balance_drift available +5",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 5,
        },
        True,
    ),
    (
        "reject zero delta_each",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 0,
        },
        False,
    ),
    (
        "reject float delta_each",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 1.0,
        },
        False,
    ),
    (
        "reject drift on unknown SKU",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-404",
            "delta_each": 1,
        },
        False,
    ),
    (
        "reject drift with blank bucket",
        {
            "op": "inject_balance_drift",
            "bucket": "   ",
            "sku_id": "SKU-1",
            "delta_each": 1,
        },
        False,
    ),
    (
        "inject_balance_drift reserved -3",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:RESERVED",
            "sku_id": "SKU-1",
            "delta_each": -3,
        },
        True,
    ),
    (
        "reconcile_sku detects drift and freezes the location",
        {"op": "reconcile_sku", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject submit_po touching a frozen location",
        {
            "op": "submit_po",
            "po_id": "PO-FROZEN",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        False,
    ),
    (
        "rebuild_projection restores balances and lifts the freeze",
        {"op": "rebuild_projection", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reconcile_sku is clean after a rebuild",
        {"op": "reconcile_sku", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "submit_po succeeds again after the rebuild",
        {
            "op": "submit_po",
            "po_id": "PO-CLEAN",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject reconcile_sku for unknown DC",
        {"op": "reconcile_sku", "dc_id": "DC-404", "sku_id": "SKU-1"},
        False,
    ),
    (
        "reject rebuild_projection for unknown SKU",
        {"op": "rebuild_projection", "dc_id": "DC-1", "sku_id": "SKU-404"},
        False,
    ),
    (
        "get_balance available is back to the ledger total",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        True,
    ),
]

AFFINITY_CHECKS: list[Check] = [
    (
        "set_store_dc_affinity DC-2 then DC-3",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-2", "DC-3"]},
        True,
    ),
    (
        "reject empty dc_priority",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": []},
        False,
    ),
    (
        "reject duplicate dc_priority",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-2", "DC-2"]},
        False,
    ),
    (
        "reject unknown DC in dc_priority",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-404"]},
        False,
    ),
    (
        "reject non-list dc_priority",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": "DC-2"},
        False,
    ),
    (
        "reject non-string entry in dc_priority",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": [1]},
        False,
    ),
    (
        "reject affinity for unknown store",
        {"op": "set_store_dc_affinity", "store_id": "ST-404", "dc_priority": ["DC-2"]},
        False,
    ),
    (
        "submit_po without dc_id uses the first affinity DC",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-1",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "inject drift into DC-2 available to freeze it",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-2:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 1,
        },
        True,
    ),
    (
        "reconcile_sku freezes DC-2 for SKU-1",
        {"op": "reconcile_sku", "dc_id": "DC-2", "sku_id": "SKU-1"},
        True,
    ),
    (
        "submit_po skips the frozen affinity DC",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-2",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        True,
    ),
    (
        "rebuild_projection lifts the DC-2 freeze",
        {"op": "rebuild_projection", "dc_id": "DC-2", "sku_id": "SKU-1"},
        True,
    ),
    (
        "submit_po falls through an understocked affinity DC",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-3",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 50, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject submit_po when no affinity DC is eligible",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-4",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1000, "unit": "EACH"}],
        },
        False,
    ),
    (
        "submit_po with dc_id None routes through affinity",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-5",
            "store_id": "ST-2",
            "dc_id": None,
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        True,
    ),
    (
        "replace the affinity list with DC-3 first",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-3", "DC-2"]},
        True,
    ),
    (
        "submit_po honors the replaced priority order",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-6",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        True,
    ),
    (
        "explicit dc_id still overrides the affinity list",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-7",
            "store_id": "ST-2",
            "dc_id": "DC-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject submit_po without dc_id when no affinity is configured",
        {
            "op": "submit_po",
            "po_id": "PO-AFF-8",
            "store_id": "ST-1",
            "unit_price": 0,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
]


SPLIT_CHECKS: list[Check] = [
    (
        "reject non-bool allow_split",
        {
            "op": "submit_po",
            "po_id": "PO-S0",
            "store_id": "ST-3",
            "dc_id": "DC-1",
            "unit_price": 1,
            "allow_split": "true",
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "partial availability splits into -A and -B",
        {
            "op": "submit_po",
            "po_id": "PO-S1",
            "store_id": "ST-3",
            "dc_id": "DC-1",
            "unit_price": 2,
            "allow_split": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 15, "unit": "EACH"}],
        },
        True,
    ),
    ("get split root", {"op": "get_po", "po_id": "PO-S1"}, True),
    ("get split immediate child", {"op": "get_po", "po_id": "PO-S1-A"}, True),
    ("get split backorder child", {"op": "get_po", "po_id": "PO-S1-B"}, True),
    (
        "dispatch the reserved split child",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "E-SP-1",
            "idempotency_key": "K-SP-1",
            "po_id": "PO-S1-A",
            "shipment_id": "SH-1",
        },
        True,
    ),
    (
        "split picks the affinity DC serving the most EACH",
        {
            "op": "submit_po",
            "po_id": "PO-S2",
            "store_id": "ST-3",
            "unit_price": 1,
            "allow_split": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "zero availability backorders the whole PO",
        {
            "op": "submit_po",
            "po_id": "PO-S3",
            "store_id": "ST-3",
            "dc_id": "DC-3",
            "unit_price": 7,
            "allow_split": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 4, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject a split PO that exceeds credit",
        {
            "op": "submit_po",
            "po_id": "PO-S4",
            "store_id": "ST-3",
            "dc_id": "DC-3",
            "unit_price": 10000,
            "allow_split": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "stock in for a fully available split PO",
        {
            "op": "stock_in",
            "movement_id": "M-SP-3",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 100,
            "unit": "EACH",
        },
        True,
    ),
    (
        "full availability keeps one RESERVED PO",
        {
            "op": "submit_po",
            "po_id": "PO-S5",
            "store_id": "ST-3",
            "dc_id": "DC-3",
            "unit_price": 2,
            "allow_split": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "allow_split omitted keeps all-or-nothing rejection",
        {
            "op": "submit_po",
            "po_id": "PO-S6",
            "store_id": "ST-3",
            "dc_id": "DC-3",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 200, "unit": "EACH"}],
        },
        False,
    ),
]


TRANSFER_CHECKS: list[Check] = [
    (
        "initiate DC transfer of 2 CASE",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "CASE",
        },
        True,
    ),
    ("get_transfer", {"op": "get_transfer", "transfer_id": "T-1"}, True),
    (
        "reject duplicate transfer_id",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject transfer to the same DC",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-SAME",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject transfer with unknown destination DC",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-404",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-404",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject transfer with unknown SKU",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-SKU",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-404",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject float quantity on transfer",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-FLOAT",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 2.0,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject zero quantity on transfer",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-ZERO",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 0,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject unknown unit on transfer",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-UNIT",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "BOX",
        },
        False,
    ),
    (
        "reject transfer exceeding source availability",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-OVER",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 1000,
            "unit": "EACH",
        },
        False,
    ),
    (
        "get_balance source DC after initiation",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        True,
    ),
    (
        "get_balance IN_TRANSIT_INTER_DC",
        {"op": "get_balance", "bucket": "IN_TRANSIT_INTER_DC", "sku_id": "SKU-1"},
        True,
    ),
    ("complete_dc_transfer", {"op": "complete_dc_transfer", "transfer_id": "T-1"}, True),
    (
        "reject duplicate completion",
        {"op": "complete_dc_transfer", "transfer_id": "T-1"},
        False,
    ),
    ("get_transfer after completion", {"op": "get_transfer", "transfer_id": "T-1"}, True),
    (
        "get_balance destination DC after completion",
        {"op": "get_balance", "bucket": "DC:DC-2:AVAILABLE", "sku_id": "SKU-1"},
        True,
    ),
    (
        "get_balance IN_TRANSIT_INTER_DC is emptied",
        {"op": "get_balance", "bucket": "IN_TRANSIT_INTER_DC", "sku_id": "SKU-1"},
        True,
    ),
    ("reject unknown transfer lookup", {"op": "get_transfer", "transfer_id": "T-404"}, False),
    (
        "reject completing an unknown transfer",
        {"op": "complete_dc_transfer", "transfer_id": "T-404"},
        False,
    ),
]


TRANSFER_FREEZE_CHECKS: list[Check] = [
    (
        "initiate a transfer that will be frozen at its destination",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-F1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
        },
        True,
    ),
    (
        "inject drift at the destination DC",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-2:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 1,
        },
        True,
    ),
    (
        "reconcile_sku freezes the destination location",
        {"op": "reconcile_sku", "dc_id": "DC-2", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject completion into a frozen destination",
        {"op": "complete_dc_transfer", "transfer_id": "T-F1"},
        False,
    ),
    (
        "rebuild_projection lifts the destination freeze",
        {"op": "rebuild_projection", "dc_id": "DC-2", "sku_id": "SKU-1"},
        True,
    ),
    (
        "complete_dc_transfer succeeds after the rebuild",
        {"op": "complete_dc_transfer", "transfer_id": "T-F1"},
        True,
    ),
    (
        "inject drift at the source DC",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:RESERVED",
            "sku_id": "SKU-1",
            "delta_each": 2,
        },
        True,
    ),
    (
        "reconcile_sku freezes the source location",
        {"op": "reconcile_sku", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject initiation from a frozen source",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-F2",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
]


ALLOCATION_CHECKS: list[Check] = [
    (
        "reject unknown store in requests",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-404", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject repeated store in requests",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [
                {"store_id": "ST-1", "quantity": 1, "unit": "EACH"},
                {"store_id": "ST-1", "quantity": 2, "unit": "EACH"},
            ],
        },
        False,
    ),
    (
        "reject float quantity in requests",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-1", "quantity": 2.0, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject unknown unit in requests",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-1", "quantity": 1, "unit": "BOX"}],
        },
        False,
    ),
    (
        "reject empty requests",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [],
        },
        False,
    ),
    (
        "reject unknown SKU",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-404",
            "requests": [{"store_id": "ST-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject unknown DC",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-X",
            "dc_id": "DC-404",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "allocate within availability grants every request in full",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [
                {"store_id": "ST-1", "quantity": 3, "unit": "EACH"},
                {"store_id": "ST-2", "quantity": 2, "unit": "EACH"},
                {"store_id": "ST-3", "quantity": 1, "unit": "EACH"},
            ],
        },
        True,
    ),
    (
        "scarce allocation rations the remaining 4 EACH by tier weight",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [
                {"store_id": "ST-3", "quantity": 10, "unit": "EACH"},
                {"store_id": "ST-1", "quantity": 10, "unit": "EACH"},
                {"store_id": "ST-2", "quantity": 10, "unit": "EACH"},
            ],
        },
        True,
    ),
    (
        "reject duplicate allocation_id",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "empty pool still reports zero grants",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-3",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-1", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "inject drift at the contested location",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 1,
        },
        True,
    ),
    (
        "reconcile_sku freezes the contested location",
        {"op": "reconcile_sku", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject allocation at a frozen location",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-4",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
    (
        "rebuild_projection lifts the freeze",
        {"op": "rebuild_projection", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "stock 12 more EACH for a mixed-unit allocation",
        {
            "op": "stock_in",
            "movement_id": "M-ALLOC-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 12,
            "unit": "EACH",
        },
        True,
    ),
    (
        "mixed-unit scarce allocation (2 CASE vs 12 EACH)",
        {
            "op": "allocate_fair_share",
            "allocation_id": "FA-4",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "requests": [
                {"store_id": "ST-1", "quantity": 2, "unit": "CASE"},
                {"store_id": "ST-2", "quantity": 12, "unit": "EACH"},
            ],
        },
        True,
    ),
    (
        "get_balance DC available after allocations",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        True,
    ),
]


LOT_CHECKS: list[Check] = [
    (
        "receive LOT-1 (expires 2026-03-01)",
        {
            "op": "receive_lot",
            "lot_id": "LOT-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        },
        True,
    ),
    (
        "receive LOT-2 (expires 2026-01-15)",
        {
            "op": "receive_lot",
            "lot_id": "LOT-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 6,
            "unit": "EACH",
            "expiry_date": "2026-01-15",
        },
        True,
    ),
    (
        "receive LOT-3 (expires 2026-01-05)",
        {
            "op": "receive_lot",
            "lot_id": "LOT-3",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 4,
            "unit": "EACH",
            "expiry_date": "2026-01-05",
        },
        True,
    ),
    (
        "reject duplicate lot_id",
        {
            "op": "receive_lot",
            "lot_id": "LOT-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        },
        False,
    ),
    (
        "reject impossible expiry date",
        {
            "op": "receive_lot",
            "lot_id": "LOT-X",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "expiry_date": "2026-02-30",
        },
        False,
    ),
    (
        "reject float quantity on a lot receipt",
        {
            "op": "receive_lot",
            "lot_id": "LOT-Y",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 2.0,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        },
        False,
    ),
    (
        "reject unknown DC on a lot receipt",
        {
            "op": "receive_lot",
            "lot_id": "LOT-Z",
            "dc_id": "DC-404",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        },
        False,
    ),
    (
        "reserve 8 EACH FEFO (LOT-2 then LOT-1; LOT-3 already expired)",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 8,
            "unit": "EACH",
            "unit_price": 5,
            "as_of_date": "2026-01-10",
        },
        True,
    ),
    ("get_po for a FEFO PO", {"op": "get_po", "po_id": "PO-L1"}, True),
    (
        "reject duplicate FEFO po_id",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "unit_price": 5,
            "as_of_date": "2026-01-10",
        },
        False,
    ),
    (
        "reject FEFO PO uncovered by eligible lots",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 200,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-10",
        },
        False,
    ),
    (
        "reject FEFO PO over the store credit limit",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L3",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "unit_price": 200,
            "as_of_date": "2026-01-20",
        },
        False,
    ),
    (
        "quarantine expired lots as of 2026-01-20",
        {
            "op": "quarantine_expired_lots",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "as_of_date": "2026-01-20",
        },
        True,
    ),
    (
        "reserve the last eligible lot (LOT-1, 8 EACH left)",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L4",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 8,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-20",
        },
        True,
    ),
    (
        "receive an already expired lot",
        {
            "op": "receive_lot",
            "lot_id": "LOT-4",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 5,
            "unit": "EACH",
            "expiry_date": "2026-01-01",
        },
        True,
    ),
    (
        "reject a FEFO PO when only expired lots remain",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L5",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-06-01",
        },
        False,
    ),
    (
        "get_balance expired loss bucket",
        {"op": "get_balance", "bucket": "LOSS:EXPIRED", "sku_id": "SKU-1"},
        True,
    ),
]


def _fresh_lot_recall_code_system() -> Any:
    """A lot-bearing system with one active and one already recalled lot."""
    system = _fresh_lot_system()
    system.handle(
        {
            "op": "receive_lot",
            "lot_id": "LOT-OK",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 5,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        }
    )
    system.handle(
        {
            "op": "receive_lot",
            "lot_id": "LOT-DONE",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 5,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        }
    )
    system.handle(
        {"op": "recall_lot", "lot_id": "LOT-DONE", "reason": "already recalled"}
    )
    return system


LOT_RECALL_CODE_CHECKS: list[CodeCheck] = [
    (
        "recall an unknown lot",
        {"op": "recall_lot", "lot_id": "LOT-404", "reason": "gone"},
        "NOT_FOUND",
    ),
    (
        "recall without a lot_id",
        {"op": "recall_lot", "reason": "gone"},
        "NOT_FOUND",
    ),
    (
        "recall with an empty reason",
        {"op": "recall_lot", "lot_id": "LOT-OK", "reason": "   "},
        "VALIDATION",
    ),
    (
        "recall an already recalled lot",
        {"op": "recall_lot", "lot_id": "LOT-DONE", "reason": "twice"},
        "INVALID_STATE",
    ),
    (
        "a store actor cannot recall a lot",
        {
            "op": "recall_lot",
            "lot_id": "LOT-OK",
            "reason": "not allowed",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        "FORBIDDEN",
    ),
    (
        "a warehouse actor cannot recall a lot",
        {
            "op": "recall_lot",
            "lot_id": "LOT-OK",
            "reason": "not allowed",
            "actor": {"type": "WMS", "id": "WMS-1"},
        },
        "FORBIDDEN",
    ),
    (
        "trace an unknown lot",
        {"op": "get_lot_trace", "lot_id": "LOT-404"},
        "NOT_FOUND",
    ),
]


def _fresh_system() -> Any:
    """Return a new system with the shared master data already registered."""
    system = create_system()
    for request in MASTER_DATA_SETUP:
        system.handle(request)
    return system


def _fresh_po_system() -> Any:
    """Return a fresh system with a credit-bearing store and 100 SKU-1 at DC-1."""
    system = _fresh_system()
    system.handle(
        {
            "op": "register_store",
            "store_id": "ST-2",
            "name": "Standard Two",
            "tier": "STANDARD",
            "credit_limit": 1000,
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-PO-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 100,
            "unit": "EACH",
        }
    )
    return system


def _fresh_affinity_system() -> Any:
    """Return a fresh system with DC-2/DC-3, a credit-bearing store and their stock."""
    system = _fresh_system()
    for dc_id in ("DC-2", "DC-3"):
        system.handle(
            {
                "op": "register_dc",
                "dc_id": dc_id,
                "name": f"{dc_id} DC",
                "region": "SOUTH",
            }
        )
    system.handle(
        {
            "op": "register_store",
            "store_id": "ST-2",
            "name": "Standard Two",
            "tier": "STANDARD",
            "credit_limit": 100000,
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-AFF-1",
            "dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-AFF-2",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 500,
            "unit": "EACH",
        }
    )
    return system


def _fresh_split_system() -> Any:
    """Return a fresh system with two stocked affinity DCs for split checks."""
    system = _fresh_system()
    for dc_id in ("DC-2", "DC-3"):
        system.handle(
            {
                "op": "register_dc",
                "dc_id": dc_id,
                "name": f"{dc_id} DC",
                "region": "SOUTH",
            }
        )
    system.handle(
        {
            "op": "register_store",
            "store_id": "ST-3",
            "name": "Standard Three",
            "tier": "STANDARD",
            "credit_limit": 1000,
        }
    )
    for movement_id, dc_id, quantity in (
        ("M-SP-1", "DC-1", 10),
        ("M-SP-2", "DC-2", 3),
    ):
        system.handle(
            {
                "op": "stock_in",
                "movement_id": movement_id,
                "dc_id": dc_id,
                "sku_id": "SKU-1",
                "quantity": quantity,
                "unit": "EACH",
            }
        )
    system.handle(
        {
            "op": "set_store_dc_affinity",
            "store_id": "ST-3",
            "dc_priority": ["DC-2", "DC-1"],
        }
    )
    return system


def _fresh_inbound_system() -> Any:
    """Return a fresh system with a second supplier registered for inbound checks."""
    system = _fresh_system()
    system.handle({"op": "register_supplier", "supplier_id": "SUP-2", "name": "Other Co"})
    return system


def _fresh_dispatch_system() -> Any:
    """Return a fresh PO system with PO-1 submitted and therefore RESERVED."""
    system = _fresh_po_system()
    system.handle(
        {
            "op": "submit_po",
            "po_id": "PO-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        }
    )
    return system


def _fresh_transfer_system() -> Any:
    """Return a fresh system with DC-1 stocked and a same-region DC-2 to transfer into."""
    system = _fresh_po_system()
    system.handle(
        {"op": "register_dc", "dc_id": "DC-2", "name": "DC-2 DC", "region": "NORTH"}
    )
    return system


def _fresh_region_system() -> Any:
    """Return a PO system with a NORTH/DC-2 and a SOUTH/DC-3 DC, both stocked."""
    system = _fresh_po_system()
    for dc_id, region in (("DC-2", "NORTH"), ("DC-3", "SOUTH")):
        system.handle(
            {
                "op": "register_dc",
                "dc_id": dc_id,
                "name": f"{dc_id} DC",
                "region": region,
            }
        )
    for movement_id, dc_id, quantity in (
        ("M-REG-1", "DC-2", 50),
        ("M-REG-2", "DC-3", 40),
    ):
        system.handle(
            {
                "op": "stock_in",
                "movement_id": movement_id,
                "dc_id": dc_id,
                "sku_id": "SKU-1",
                "quantity": quantity,
                "unit": "EACH",
            }
        )
    return system


def _fresh_region_lot_system() -> Any:
    """Return a region system with ST-2 in NORTH and one 40 EACH lot per region."""
    system = _fresh_region_system()
    system.handle({"op": "set_store_region", "store_id": "ST-2", "region": "NORTH"})
    for lot_id, dc_id in (("LOT-R1", "DC-1"), ("LOT-R3", "DC-3")):
        system.handle(
            {
                "op": "receive_lot",
                "lot_id": lot_id,
                "dc_id": dc_id,
                "sku_id": "SKU-1",
                "quantity": 40,
                "unit": "EACH",
                "expiry_date": "2026-12-01",
            }
        )
    return system


def _fresh_allocation_system() -> Any:
    """Return a fresh system with three tiered stores and 10 SKU-1 EACH at DC-1."""
    system = _fresh_system()
    for store_id, tier in (("ST-2", "STANDARD"), ("ST-3", "OUTLET")):
        system.handle(
            {
                "op": "register_store",
                "store_id": store_id,
                "name": f"{tier} store",
                "tier": tier,
                "credit_limit": 0,
            }
        )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-ALLOC-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
        }
    )
    return system


def _fresh_lot_system() -> Any:
    """Return a fresh credit-bearing system with no lots received yet."""
    return _fresh_po_system()


def _fresh_atp_system() -> Any:
    """Return a system exercising every echelon the ATP query synthesizes.

    DC-1 holds 206 SKU-1 EACH (100 stocked, 60 + 40 tracked lots, 6 received
    from a supplier PO), 10 of them reserved by a store PO, 30 still inbound on
    two supplier POs, 7 inbound on an in-transit inter-DC transfer, and 9
    backordered SKU-2 EACH.
    """
    system = _fresh_po_system()
    system.handle(
        {"op": "register_dc", "dc_id": "DC-2", "name": "DC-2 DC", "region": "NORTH"}
    )
    system.handle(
        {
            "op": "register_sku",
            "sku_id": "SKU-2",
            "name": "Gadget",
            "supplier_id": "SUP-1",
            "units_per_case": 12,
            "cases_per_pallet": 40,
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-ATP-1",
            "dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 20,
            "unit": "EACH",
        }
    )
    for lot_id, quantity, expiry_date in (
        ("LOT-A", 60, "2026-03-01"),
        ("LOT-B", 40, "2026-02-01"),
    ):
        system.handle(
            {
                "op": "receive_lot",
                "lot_id": lot_id,
                "dc_id": "DC-1",
                "sku_id": "SKU-1",
                "quantity": quantity,
                "unit": "EACH",
                "expiry_date": expiry_date,
            }
        )
    for spo_id, quantity, unit in (("SPO-1", 2, "CASE"), ("SPO-2", 1, "CASE")):
        system.handle(
            {
                "op": "create_supplier_po",
                "spo_id": spo_id,
                "supplier_id": "SUP-1",
                "dc_id": "DC-1",
                "sku_id": "SKU-1",
                "quantity": quantity,
                "unit": unit,
            }
        )
    system.handle({"op": "acknowledge_supplier_po", "spo_id": "SPO-1"})
    system.handle(
        {
            "op": "receive_supplier_goods",
            "grn_id": "GRN-ATP-1",
            "spo_id": "SPO-1",
            "quantity": 6,
            "unit": "EACH",
        }
    )
    system.handle(
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "TR-ATP-1",
            "from_dc_id": "DC-2",
            "to_dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 7,
            "unit": "EACH",
        }
    )
    system.handle(
        {
            "op": "submit_po",
            "po_id": "PO-ATP-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-2", "quantity": 9, "unit": "EACH"}],
            "allow_split": True,
        }
    )
    system.handle(
        {
            "op": "submit_po",
            "po_id": "PO-ATP-2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        }
    )
    return system


def _fresh_dispatched_po_system() -> Any:
    """Return a fresh PO system whose PO-1 for 10 SKU-1 EACH is DISPATCHED."""
    system = _fresh_dispatch_system()
    system.handle(
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-D1",
            "idempotency_key": "IDK-D1",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        }
    )
    return system


def _fresh_rma_system() -> Any:
    """Return a fresh system with 10 SKU-1 EACH received onto store ST-2."""
    system = _fresh_dispatched_po_system()
    system.handle(
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-S1",
            "idempotency_key": "IDK-S1",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        }
    )
    return system


RMA_DRAFT: dict[str, Any] = {
    "op": "create_rma",
    "rma_id": "RMA-1",
    "store_id": "ST-2",
    "dc_id": "DC-1",
    "sku_id": "SKU-1",
    "quantity": 4,
    "unit": "EACH",
    "unit_credit": 7,
    "reason": "DAMAGED_PACKAGING",
}

RMA_DATA: dict[str, Any] = {
    "rma_id": "RMA-1",
    "store_id": "ST-2",
    "dc_id": "DC-1",
    "sku_id": "SKU-1",
    "quantity_each": 4,
    "total_credit": 28,
    "reason": "DAMAGED_PACKAGING",
    "status": "IN_QUARANTINE",
}

ATP_CHECKS: list[Check] = [
    (
        "get_atp for the stocked SKU",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "get_atp with as_of_date",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": "2026-02-15"},
        True,
    ),
    (
        "get_atp with an explicit null as_of_date",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": None},
        True,
    ),
    (
        "get_atp for the backordered SKU",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-2"},
        True,
    ),
    (
        "reject get_atp for an unknown DC",
        {"op": "get_atp", "dc_id": "DC-404", "sku_id": "SKU-1"},
        False,
    ),
    (
        "reject get_atp for an unknown SKU",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-404"},
        False,
    ),
    (
        "reject a non-padded as_of_date",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": "2026-2-15"},
        False,
    ),
    (
        "reject an impossible as_of_date",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": "2026-02-30"},
        False,
    ),
    (
        "reject a non-string as_of_date",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": 20260215},
        False,
    ),
    (
        "reject get_atp without a sku_id",
        {"op": "get_atp", "dc_id": "DC-1"},
        False,
    ),
    (
        "get_atp repeated after the query stays consistent",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
]

DISCREPANCY_CHECKS: list[Check] = [
    (
        "reject a discrepancy for an unknown PO",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-0",
            "po_id": "PO-404",
            "sku_id": "SKU-1",
            "good_each": 10,
            "damaged_each": 0,
        },
        False,
    ),
    (
        "reject a float good_each",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-F",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 10.0,
            "damaged_each": 0,
        },
        False,
    ),
    (
        "reject a bool damaged_each",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-B",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 9,
            "damaged_each": True,
        },
        False,
    ),
    (
        "reject a SKU that is not on the PO",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-SKU",
            "po_id": "PO-1",
            "sku_id": "SKU-2",
            "good_each": 1,
            "damaged_each": 0,
        },
        False,
    ),
    (
        "reject good + damaged above the shipped quantity",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-OVER",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 8,
            "damaged_each": 5,
        },
        False,
    ),
    (
        "reject a blank receipt_id",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "  ",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 1,
            "damaged_each": 0,
        },
        False,
    ),
    (
        "accept a discrepant receipt (7 good, 2 damaged, 1 short)",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-1",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 7,
            "damaged_each": 2,
        },
        True,
    ),
    (
        "reject a duplicate receipt_id",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-1",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 1,
            "damaged_each": 0,
        },
        False,
    ),
    (
        "reject a second receipt on the closed PO",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-2",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 1,
            "damaged_each": 0,
        },
        False,
    ),
]

RMA_CHECKS: list[Check] = [
    (
        "reject an RMA for an unknown store",
        {
            "op": "create_rma",
            "rma_id": "RMA-0",
            "store_id": "ST-404",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "unit_credit": 5,
            "reason": "DAMAGED_PACKAGING",
        },
        False,
    ),
    (
        "reject a blank RMA reason",
        {**RMA_DRAFT, "rma_id": "RMA-BLANK", "reason": "   "},
        False,
    ),
    (
        "reject a float unit_credit",
        {**RMA_DRAFT, "rma_id": "RMA-FLOAT", "unit_credit": 7.0},
        False,
    ),
    (
        "reject a zero RMA quantity",
        {**RMA_DRAFT, "rma_id": "RMA-ZERO", "quantity": 0},
        False,
    ),
    ("accept create_rma for 4 EACH", RMA_DRAFT, True),
    (
        "reject a duplicate rma_id",
        {**RMA_DRAFT, "quantity": 1},
        False,
    ),
    (
        "reject an RMA above the store's on-hand stock",
        {**RMA_DRAFT, "rma_id": "RMA-OVER", "quantity": 100},
        False,
    ),
    (
        "reject disposal of an unknown RMA",
        {"op": "dispose_rma", "rma_id": "RMA-404", "disposition": "RESTOCK"},
        False,
    ),
    (
        "reject an unknown disposition",
        {"op": "dispose_rma", "rma_id": "RMA-1", "disposition": "BURN"},
        False,
    ),
    (
        "restock the quarantined RMA",
        {"op": "dispose_rma", "rma_id": "RMA-1", "disposition": "RESTOCK"},
        True,
    ),
    (
        "reject a duplicate disposal",
        {"op": "dispose_rma", "rma_id": "RMA-1", "disposition": "RETURN_TO_VENDOR"},
        False,
    ),
]


def _fresh_frozen_rma_system() -> Any:
    """Return a fresh RMA system whose `(DC-1, SKU-1)` location is frozen."""
    system = _fresh_rma_system()
    system.handle(
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": -1,
        }
    )
    system.handle({"op": "reconcile_sku", "dc_id": "DC-1", "sku_id": "SKU-1"})
    system.handle(RMA_DRAFT)
    return system


RMA_FREEZE_CHECKS: list[Check] = [
    (
        "reject a restock into a frozen location",
        {"op": "dispose_rma", "rma_id": "RMA-1", "disposition": "RESTOCK"},
        False,
    ),
    (
        "return the frozen RMA to the vendor instead",
        {"op": "dispose_rma", "rma_id": "RMA-1", "disposition": "RETURN_TO_VENDOR"},
        True,
    ),
]

ValueCheck = tuple[str, dict[str, Any], dict[str, Any]]

ATP_VALUE_CHECKS: list[ValueCheck] = [
    (
        "ATP snapshot without as_of_date",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "available_each": 196,
            "reserved_each": 10,
            "inbound_po_each": 30,
            "in_transit_in_each": 7,
            "backordered_each": 0,
            "net_atp_each": 233,
            "lots": [
                {"lot_id": "LOT-B", "expiry_date": "2026-02-01", "available_each": 40},
                {"lot_id": "LOT-A", "expiry_date": "2026-03-01", "available_each": 60},
            ],
        },
    ),
    (
        "ATP snapshot with as_of_date 2026-02-15 drops expired LOT-B",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": "2026-02-15"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "available_each": 156,
            "reserved_each": 10,
            "inbound_po_each": 30,
            "in_transit_in_each": 7,
            "backordered_each": 0,
            "net_atp_each": 193,
            "lots": [
                {"lot_id": "LOT-A", "expiry_date": "2026-03-01", "available_each": 60},
            ],
        },
    ),
    (
        "ATP snapshot with as_of_date 2026-03-01 drops both lots",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1", "as_of_date": "2026-03-01"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "available_each": 96,
            "reserved_each": 10,
            "inbound_po_each": 30,
            "in_transit_in_each": 7,
            "backordered_each": 0,
            "net_atp_each": 133,
            "lots": [],
        },
    ),
    (
        "ATP snapshot for the backordered SKU-2",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-2"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-2",
            "available_each": 0,
            "reserved_each": 0,
            "inbound_po_each": 0,
            "in_transit_in_each": 0,
            "backordered_each": 9,
            "net_atp_each": -9,
            "lots": [],
        },
    ),
    (
        "ATP snapshot for DC-2 (empty echelons)",
        {"op": "get_atp", "dc_id": "DC-2", "sku_id": "SKU-1"},
        {
            "dc_id": "DC-2",
            "sku_id": "SKU-1",
            "available_each": 13,
            "reserved_each": 0,
            "inbound_po_each": 0,
            "in_transit_in_each": 0,
            "backordered_each": 0,
            "net_atp_each": 13,
            "lots": [],
        },
    ),
]


STORE_RECEIPT_DATA: dict[str, Any] = {
    "event_id": "EVT-R1",
    "idempotency_key": "IDK-R1",
    "po_id": "PO-1",
    "shipment_id": "SHP-1",
    "store_id": "ST-2",
    "status": "DELIVERED",
    "total_received_each": 10,
    "anomaly": None,
}

DELIVERED_PO_DATA: dict[str, Any] = {
    "po_id": "PO-1",
    "store_id": "ST-2",
    "dc_id": "DC-1",
    "status": "DELIVERED",
    "total_cost": 50,
    "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
}

DISPATCH_DATA: dict[str, Any] = {
    "event_id": "EVT-1",
    "idempotency_key": "IDK-1",
    "po_id": "PO-1",
    "shipment_id": "SHP-1",
    "dc_id": "DC-1",
    "status": "DISPATCHED",
    "total_dispatched_each": 10,
}

COMPLETING_DISPATCH_DATA: dict[str, Any] = {
    "event_id": "EVT-1",
    "idempotency_key": "IDK-1",
    "po_id": "PO-1",
    "shipment_id": "SHP-1",
    "dc_id": "DC-1",
    "status": "DELIVERED",
    "total_dispatched_each": 10,
}

# The full lot identity lifecycle on one fresh system: receive, FEFO reserve,
# recall with a re-pick, dispatch, store receipt, recall with store stock, and a
# recall that cannot re-pick and therefore backorders its PO.
LOT_TRACE_VALUE_CHECKS: list[ValueCheck] = [
    (
        "receive LOT-A (10 EACH)",
        {
            "op": "receive_lot",
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "expiry_date": "2026-03-01",
        },
        {
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-03-01",
            "available_each": 10,
            "reserved_each": 0,
            "expired_each": 0,
        },
    ),
    (
        "receive LOT-B (6 EACH)",
        {
            "op": "receive_lot",
            "lot_id": "LOT-B",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 6,
            "unit": "EACH",
            "expiry_date": "2026-02-01",
        },
        {
            "lot_id": "LOT-B",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-02-01",
            "available_each": 6,
            "reserved_each": 0,
            "expired_each": 0,
        },
    ),
    (
        "reserve 8 EACH FEFO (LOT-B 6, then LOT-A 2)",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-T1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 8,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-10",
        },
        {
            "po_id": "PO-T1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "status": "RESERVED",
            "total_cost": 8,
            "quantity_each": 8,
            "lot_allocations": [
                {"lot_id": "LOT-B", "expiry_date": "2026-02-01", "quantity_each": 6},
                {"lot_id": "LOT-A", "expiry_date": "2026-03-01", "quantity_each": 2},
            ],
        },
    ),
    (
        "trace LOT-A after the FEFO reservation",
        {"op": "get_lot_trace", "lot_id": "LOT-A"},
        {
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-03-01",
            "status": "ACTIVE",
            "available_each": 8,
            "reserved_each": 2,
            "in_transit_each": 0,
            "store_on_hand_each": 0,
            "quarantined_each": 0,
            "expired_each": 0,
            "store_breakdown": [],
        },
    ),
    (
        "recall LOT-B re-picks PO-T1 from LOT-A",
        {"op": "recall_lot", "lot_id": "LOT-B", "reason": "contamination"},
        {
            "lot_id": "LOT-B",
            "status": "RECALLED",
            "quarantined_available_each": 0,
            "quarantined_reserved_each": 6,
            "quarantined_store_each": 0,
            "in_transit_flagged_each": 0,
            "repicked_pos": ["PO-T1"],
            "backordered_pos": [],
            "recall_rmas": [],
        },
    ),
    (
        "trace the recalled LOT-B",
        {"op": "get_lot_trace", "lot_id": "LOT-B"},
        {
            "lot_id": "LOT-B",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-02-01",
            "status": "RECALLED",
            "available_each": 0,
            "reserved_each": 0,
            "in_transit_each": 0,
            "store_on_hand_each": 0,
            "quarantined_each": 6,
            "expired_each": 0,
            "store_breakdown": [],
        },
    ),
    (
        "trace LOT-A after the re-pick",
        {"op": "get_lot_trace", "lot_id": "LOT-A"},
        {
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-03-01",
            "status": "ACTIVE",
            "available_each": 2,
            "reserved_each": 8,
            "in_transit_each": 0,
            "store_on_hand_each": 0,
            "quarantined_each": 0,
            "expired_each": 0,
            "store_breakdown": [],
        },
    ),
    (
        "dispatch the re-picked PO-T1",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EV-LOT-D1",
            "idempotency_key": "IDK-LOT-D1",
            "po_id": "PO-T1",
            "shipment_id": "SHP-LOT-1",
        },
        {
            "event_id": "EV-LOT-D1",
            "idempotency_key": "IDK-LOT-D1",
            "po_id": "PO-T1",
            "shipment_id": "SHP-LOT-1",
            "dc_id": "DC-1",
            "status": "DISPATCHED",
            "total_dispatched_each": 8,
        },
    ),
    (
        "trace LOT-A in transit",
        {"op": "get_lot_trace", "lot_id": "LOT-A"},
        {
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-03-01",
            "status": "ACTIVE",
            "available_each": 2,
            "reserved_each": 0,
            "in_transit_each": 8,
            "store_on_hand_each": 0,
            "quarantined_each": 0,
            "expired_each": 0,
            "store_breakdown": [],
        },
    ),
    (
        "receive PO-T1 at ST-2",
        {
            "op": "ingest_store_receipt",
            "event_id": "EV-LOT-R1",
            "idempotency_key": "IDK-LOT-R1",
            "po_id": "PO-T1",
            "shipment_id": "SHP-LOT-1",
        },
        {
            "event_id": "EV-LOT-R1",
            "idempotency_key": "IDK-LOT-R1",
            "po_id": "PO-T1",
            "shipment_id": "SHP-LOT-1",
            "store_id": "ST-2",
            "status": "DELIVERED",
            "total_received_each": 8,
            "anomaly": None,
        },
    ),
    (
        "trace LOT-A on the store's on-hand",
        {"op": "get_lot_trace", "lot_id": "LOT-A"},
        {
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-03-01",
            "status": "ACTIVE",
            "available_each": 2,
            "reserved_each": 0,
            "in_transit_each": 0,
            "store_on_hand_each": 8,
            "quarantined_each": 0,
            "expired_each": 0,
            "store_breakdown": [{"store_id": "ST-2", "quantity_each": 8}],
        },
    ),
    (
        "recall LOT-A across available and store stock",
        {"op": "recall_lot", "lot_id": "LOT-A", "reason": "post-delivery recall"},
        {
            "lot_id": "LOT-A",
            "status": "RECALLED",
            "quarantined_available_each": 2,
            "quarantined_reserved_each": 0,
            "quarantined_store_each": 8,
            "in_transit_flagged_each": 0,
            "repicked_pos": [],
            "backordered_pos": [],
            "recall_rmas": ["RCL-LOT-A-ST-2"],
        },
    ),
    (
        "trace LOT-A fully quarantined",
        {"op": "get_lot_trace", "lot_id": "LOT-A"},
        {
            "lot_id": "LOT-A",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-03-01",
            "status": "RECALLED",
            "available_each": 0,
            "reserved_each": 0,
            "in_transit_each": 0,
            "store_on_hand_each": 0,
            "quarantined_each": 10,
            "expired_each": 0,
            "store_breakdown": [],
        },
    ),
    (
        "receive LOT-C for the unrecoverable recall",
        {
            "op": "receive_lot",
            "lot_id": "LOT-C",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 4,
            "unit": "EACH",
            "expiry_date": "2026-04-01",
        },
        {
            "lot_id": "LOT-C",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2026-04-01",
            "available_each": 4,
            "reserved_each": 0,
            "expired_each": 0,
        },
    ),
    (
        "reserve PO-T2 from LOT-C",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-T2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 4,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-10",
        },
        {
            "po_id": "PO-T2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "status": "RESERVED",
            "total_cost": 4,
            "quantity_each": 4,
            "lot_allocations": [
                {"lot_id": "LOT-C", "expiry_date": "2026-04-01", "quantity_each": 4}
            ],
        },
    ),
    (
        "recall LOT-C with no other lot to re-pick from",
        {"op": "recall_lot", "lot_id": "LOT-C", "reason": "no stock left"},
        {
            "lot_id": "LOT-C",
            "status": "RECALLED",
            "quarantined_available_each": 0,
            "quarantined_reserved_each": 4,
            "quarantined_store_each": 0,
            "in_transit_flagged_each": 0,
            "repicked_pos": [],
            "backordered_pos": ["PO-T2"],
            "recall_rmas": [],
        },
    ),
    (
        "PO-T2 is backordered at zero cost",
        {"op": "get_po", "po_id": "PO-T2"},
        {
            "po_id": "PO-T2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "BACKORDERED",
            "total_cost": 0,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 4}],
        },
    ),
]

# Both arrival orders must converge on the very same ledger balances.
CLOSING_BALANCE_CHECKS: list[ValueCheck] = [
    (
        "store on-hand after the PO closed",
        {"op": "get_balance", "bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1"},
        {"bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1", "quantity_each": 10},
    ),
    (
        "IN_TRANSIT is empty after the PO closed",
        {"op": "get_balance", "bucket": "IN_TRANSIT", "sku_id": "SKU-1"},
        {"bucket": "IN_TRANSIT", "sku_id": "SKU-1", "quantity_each": 0},
    ),
    (
        "DC reserved is empty after the PO closed",
        {"op": "get_balance", "bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1", "quantity_each": 0},
    ),
    (
        "DC available after the PO closed",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "quantity_each": 90},
    ),
]

NORMAL_ORDER_VALUE_CHECKS: list[ValueCheck] = [
    (
        "dispatch the reserved PO",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        DISPATCH_DATA,
    ),
    (
        "store receipt closes the dispatched PO",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R1",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        STORE_RECEIPT_DATA,
    ),
    (
        "replayed store receipt returns the original response",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R1",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        STORE_RECEIPT_DATA,
    ),
    ("PO is delivered after a normal-order receipt", {"op": "get_po", "po_id": "PO-1"}, DELIVERED_PO_DATA),
] + CLOSING_BALANCE_CHECKS

OUT_OF_ORDER_VALUE_CHECKS: list[ValueCheck] = [
    (
        "receipt before dispatch waits in RECEIPT_PENDING_DISPATCH",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-R1",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        {
            "event_id": "EVT-R1",
            "idempotency_key": "IDK-R1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
            "store_id": "ST-2",
            "status": "RECEIPT_PENDING_DISPATCH",
            "total_received_each": 10,
            "anomaly": "OUT_OF_ORDER_RECEIPT",
        },
    ),
    (
        "pending receipt appends no ledger movement",
        {"op": "get_balance", "bucket": "IN_TRANSIT", "sku_id": "SKU-1"},
        {"bucket": "IN_TRANSIT", "sku_id": "SKU-1", "quantity_each": 0},
    ),
    (
        "pending receipt leaves the store empty",
        {"op": "get_balance", "bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1"},
        {"bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1", "quantity_each": 0},
    ),
    (
        "pending receipt leaves the stock reserved at the DC",
        {"op": "get_balance", "bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1", "quantity_each": 10},
    ),
    (
        "pending receipt parks the PO in RECEIPT_PENDING_DISPATCH",
        {"op": "get_po", "po_id": "PO-1"},
        {
            "po_id": "PO-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RECEIPT_PENDING_DISPATCH",
            "total_cost": 50,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
        },
    ),
    (
        "dispatch completes the pending receipt",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-1",
            "shipment_id": "SHP-1",
        },
        COMPLETING_DISPATCH_DATA,
    ),
    (
        "PO is delivered after an out-of-order receipt",
        {"op": "get_po", "po_id": "PO-1"},
        DELIVERED_PO_DATA,
    ),
] + CLOSING_BALANCE_CHECKS


DISCREPANCY_VALUE_CHECKS: list[ValueCheck] = [
    (
        "discrepant receipt splits 10 shipped into 7 good and 3 lost",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-1",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 7,
            "damaged_each": 2,
        },
        {
            "receipt_id": "RC-1",
            "po_id": "PO-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "shipped_each": 10,
            "good_each": 7,
            "damaged_each": 2,
            "short_each": 1,
            "status": "DELIVERED_WITH_DISCREPANCY",
        },
    ),
    (
        "the PO lands in DELIVERED_WITH_DISCREPANCY",
        {"op": "get_po", "po_id": "PO-1"},
        {
            "po_id": "PO-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "DELIVERED_WITH_DISCREPANCY",
            "total_cost": 50,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
        },
    ),
    (
        "only the good EACH reach the store",
        {"op": "get_balance", "bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1"},
        {"bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1", "quantity_each": 7},
    ),
    (
        "damaged plus short EACH land in LOSS:UNSELLABLE",
        {"op": "get_balance", "bucket": "LOSS:UNSELLABLE", "sku_id": "SKU-1"},
        {"bucket": "LOSS:UNSELLABLE", "sku_id": "SKU-1", "quantity_each": 3},
    ),
    (
        "IN_TRANSIT is fully drained by the discrepant receipt",
        {"op": "get_balance", "bucket": "IN_TRANSIT", "sku_id": "SKU-1"},
        {"bucket": "IN_TRANSIT", "sku_id": "SKU-1", "quantity_each": 0},
    ),
]

DISCREPANCY_CLEAN_VALUE_CHECKS: list[ValueCheck] = [
    (
        "a full receipt closes the PO as DELIVERED",
        {
            "op": "record_store_discrepancy_receipt",
            "receipt_id": "RC-2",
            "po_id": "PO-1",
            "sku_id": "SKU-1",
            "good_each": 10,
            "damaged_each": 0,
        },
        {
            "receipt_id": "RC-2",
            "po_id": "PO-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "shipped_each": 10,
            "good_each": 10,
            "damaged_each": 0,
            "short_each": 0,
            "status": "DELIVERED",
        },
    ),
    (
        "a full receipt loses nothing",
        {"op": "get_balance", "bucket": "LOSS:UNSELLABLE", "sku_id": "SKU-1"},
        {"bucket": "LOSS:UNSELLABLE", "sku_id": "SKU-1", "quantity_each": 0},
    ),
    (
        "a full receipt puts every EACH on the store",
        {"op": "get_balance", "bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1"},
        {"bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1", "quantity_each": 10},
    ),
]

RMA_VALUE_CHECKS: list[ValueCheck] = [
    ("create_rma books 4 EACH at 7 credit each", RMA_DRAFT, RMA_DATA),
    (
        "the returned EACH leave the store",
        {"op": "get_balance", "bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1"},
        {"bucket": "STORE:ST-2:ON_HAND", "sku_id": "SKU-1", "quantity_each": 6},
    ),
    (
        "the returned EACH wait in DC quarantine",
        {"op": "get_balance", "bucket": "DC:DC-1:QUARANTINE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:QUARANTINE", "sku_id": "SKU-1", "quantity_each": 4},
    ),
    (
        "restocking reverses the credit and clears quarantine",
        {"op": "dispose_rma", "rma_id": "RMA-1", "disposition": "RESTOCK"},
        {**RMA_DATA, "status": "RESTOCKED", "store_credit_used": 22},
    ),
    (
        "the restocked EACH return to DC available",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "quantity_each": 94},
    ),
    (
        "quarantine is empty after the disposal",
        {"op": "get_balance", "bucket": "DC:DC-1:QUARANTINE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:QUARANTINE", "sku_id": "SKU-1", "quantity_each": 0},
    ),
]

RMA_VENDOR_VALUE_CHECKS: list[ValueCheck] = [
    (
        "create an RMA whose credit exceeds the store's used credit",
        {**RMA_DRAFT, "rma_id": "RMA-V", "unit_credit": 100},
        {
            "rma_id": "RMA-V",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity_each": 4,
            "total_credit": 400,
            "reason": "DAMAGED_PACKAGING",
            "status": "IN_QUARANTINE",
        },
    ),
    (
        "a vendor return floors the reversed store credit at zero",
        {"op": "dispose_rma", "rma_id": "RMA-V", "disposition": "RETURN_TO_VENDOR"},
        {
            "rma_id": "RMA-V",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity_each": 4,
            "total_credit": 400,
            "reason": "DAMAGED_PACKAGING",
            "status": "RETURNED_TO_VENDOR",
            "store_credit_used": 0,
        },
    ),
    (
        "the vendor credit bucket holds the written-off EACH",
        {"op": "get_balance", "bucket": "VENDOR_CREDIT:SUP-1", "sku_id": "SKU-1"},
        {"bucket": "VENDOR_CREDIT:SUP-1", "sku_id": "SKU-1", "quantity_each": 4},
    ),
    (
        "a vendor return leaves DC available untouched",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "quantity_each": 90},
    ),
]


def _fresh_vendor_pack_system() -> Any:
    """Return a fresh system with SUP-2/SUP-3, stocked DC-1 and a SUP-2 pack."""
    system = _fresh_system()
    for supplier_id in ("SUP-2", "SUP-3"):
        system.handle(
            {
                "op": "register_supplier",
                "supplier_id": supplier_id,
                "name": f"Supplier {supplier_id}",
            }
        )
    system.handle(
        {
            "op": "register_store",
            "store_id": "ST-2",
            "name": "Standard Two",
            "tier": "STANDARD",
            "credit_limit": 100000,
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-VP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 100,
            "unit": "EACH",
        }
    )
    system.handle(
        {
            "op": "register_vendor_pack",
            "sku_id": "SKU-1",
            "supplier_id": "SUP-2",
            "units_per_case": 6,
            "cases_per_pallet": 10,
        }
    )
    return system


VENDOR_PACK_CHECKS: list[Check] = [
    (
        "convert_uom with a vendor pack",
        {
            "op": "convert_uom",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "PALLET",
            "supplier_id": "SUP-2",
        },
        True,
    ),
    (
        "convert_uom with the default supplier",
        {
            "op": "convert_uom",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "PALLET",
            "supplier_id": "SUP-1",
        },
        True,
    ),
    (
        "reject convert_uom with an unlinked supplier",
        {
            "op": "convert_uom",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "CASE",
            "supplier_id": "SUP-3",
        },
        False,
    ),
    (
        "reject a duplicate vendor pack",
        {
            "op": "register_vendor_pack",
            "sku_id": "SKU-1",
            "supplier_id": "SUP-2",
            "units_per_case": 5,
            "cases_per_pallet": 5,
        },
        False,
    ),
    (
        "reject a vendor pack for the SKU's default supplier",
        {
            "op": "register_vendor_pack",
            "sku_id": "SKU-1",
            "supplier_id": "SUP-1",
            "units_per_case": 5,
            "cases_per_pallet": 5,
        },
        False,
    ),
    (
        "reject a float pack size",
        {
            "op": "register_vendor_pack",
            "sku_id": "SKU-1",
            "supplier_id": "SUP-3",
            "units_per_case": 6.0,
            "cases_per_pallet": 10,
        },
        False,
    ),
    (
        "reject a vendor pack for an unknown sku",
        {
            "op": "register_vendor_pack",
            "sku_id": "SKU-9",
            "supplier_id": "SUP-3",
            "units_per_case": 6,
            "cases_per_pallet": 10,
        },
        False,
    ),
    (
        "create a supplier PO from a vendor-pack supplier",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-V1",
            "supplier_id": "SUP-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "PALLET",
        },
        True,
    ),
    (
        "reject a supplier PO from an unlinked supplier",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-V2",
            "supplier_id": "SUP-3",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "CASE",
        },
        False,
    ),
    (
        "acknowledge the vendor-pack supplier PO",
        {"op": "acknowledge_supplier_po", "spo_id": "SPO-V1"},
        True,
    ),
    (
        "receive against the vendor-pack supplier PO",
        {
            "op": "receive_supplier_goods",
            "grn_id": "GRN-V1",
            "spo_id": "SPO-V1",
            "quantity": 1,
            "unit": "PALLET",
        },
        True,
    ),
    (
        "reject a PO line with an unlinked supplier",
        {
            "op": "submit_po",
            "po_id": "PO-V1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [
                {
                    "sku_id": "SKU-1",
                    "quantity": 1,
                    "unit": "CASE",
                    "supplier_id": "SUP-3",
                }
            ],
        },
        False,
    ),
    (
        "submit a PO line converted with a vendor pack",
        {
            "op": "submit_po",
            "po_id": "PO-V2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [
                {
                    "sku_id": "SKU-1",
                    "quantity": 1,
                    "unit": "PALLET",
                    "supplier_id": "SUP-2",
                }
            ],
        },
        True,
    ),
]

VENDOR_PACK_VALUE_CHECKS: list[ValueCheck] = [
    (
        "convert_uom uses the vendor pack sizes",
        {
            "op": "convert_uom",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "PALLET",
            "supplier_id": "SUP-2",
        },
        {"sku_id": "SKU-1", "quantity_each": 120, "unit": "EACH"},
    ),
    (
        "convert_uom falls back to the SKU pack without a supplier",
        {"op": "convert_uom", "sku_id": "SKU-1", "quantity": 2, "unit": "PALLET"},
        {"sku_id": "SKU-1", "quantity_each": 960, "unit": "EACH"},
    ),
    (
        "register_vendor_pack echoes the stored pack",
        {
            "op": "register_vendor_pack",
            "sku_id": "SKU-1",
            "supplier_id": "SUP-3",
            "units_per_case": 4,
            "cases_per_pallet": 5,
        },
        {
            "sku_id": "SKU-1",
            "supplier_id": "SUP-3",
            "units_per_case": 4,
            "cases_per_pallet": 5,
        },
    ),
    (
        "a lot received under a vendor pack credits that pack's EACH",
        {
            "op": "receive_lot",
            "lot_id": "LOT-V1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 3,
            "unit": "CASE",
            "supplier_id": "SUP-2",
            "expiry_date": "2030-01-01",
        },
        {
            "lot_id": "LOT-V1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "expiry_date": "2030-01-01",
            "available_each": 18,
            "reserved_each": 0,
            "expired_each": 0,
        },
    ),
]


CLOCK_CHECKS: list[Check] = [
    ("get_clock after set_clock", {"op": "get_clock"}, True),
    ("reject backwards set_clock", {"op": "set_clock", "now": "2025-12-31"}, False),
    ("reject short clock date", {"op": "set_clock", "now": "2026-1-5"}, False),
    ("reject impossible clock date", {"op": "set_clock", "now": "2026-02-30"}, False),
    ("set_clock on the current date is a no-op", {"op": "set_clock", "now": "2026-01-05"}, True),
    ("reject backwards advance_clock", {"op": "advance_clock", "to": "2026-01-04"}, False),
    (
        "reject float ttl_days",
        {
            "op": "submit_po",
            "po_id": "PO-TTL-FLOAT",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "ttl_days": 2.0,
        },
        False,
    ),
    (
        "reject zero ttl_days",
        {
            "op": "submit_po",
            "po_id": "PO-TTL-ZERO",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "ttl_days": 0,
        },
        False,
    ),
    (
        "reject bool ttl_days",
        {
            "op": "submit_po",
            "po_id": "PO-TTL-BOOL",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "ttl_days": True,
        },
        False,
    ),
]

CLOCK_UNSET_CHECKS: list[Check] = [
    ("get_clock while unset", {"op": "get_clock"}, True),
    ("reject advance_clock while unset", {"op": "advance_clock", "to": "2026-01-05"}, False),
    (
        "reject ttl_days while the clock is unset",
        {
            "op": "submit_po",
            "po_id": "PO-U1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "ttl_days": 5,
        },
        False,
    ),
    ("reject a PO whose TTL had no clock", {"op": "get_po", "po_id": "PO-U1"}, False),
    (
        "get_atp without a date keeps the legacy unfiltered read",
        {"op": "get_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject get_cross_dock_atp with neither date nor clock",
        {"op": "get_cross_dock_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        False,
    ),
    (
        "reject quarantine_expired_lots with neither date nor clock",
        {"op": "quarantine_expired_lots", "dc_id": "DC-1", "sku_id": "SKU-1"},
        False,
    ),
    (
        "reject reserve_fefo_po with neither date nor clock",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-U2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "unit_price": 1,
        },
        False,
    ),
]

CLOCK_TTL_SETUP: list[dict[str, Any]] = [
    {
        "op": "submit_po",
        "po_id": "PO-T1",
        "store_id": "ST-2",
        "dc_id": "DC-1",
        "unit_price": 5,
        "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        "ttl_days": 10,
    },
    {
        "op": "submit_po",
        "po_id": "PO-T2",
        "store_id": "ST-2",
        "dc_id": "DC-1",
        "unit_price": 5,
        "lines": [{"sku_id": "SKU-1", "quantity": 4, "unit": "EACH"}],
        "ttl_days": 3,
    },
    {
        "op": "allocate_fair_share",
        "allocation_id": "ALLOC-1",
        "dc_id": "DC-1",
        "sku_id": "SKU-1",
        "requests": [{"store_id": "ST-2", "quantity": 5, "unit": "EACH"}],
        "ttl_days": 2,
    },
]

CLOCK_EXPIRED_CHECKS: list[Check] = [
    (
        "reject a new dispatch of an expired PO",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EV-1",
            "idempotency_key": "IDK-1",
            "po_id": "PO-T1",
            "shipment_id": "SHIP-1",
        },
        False,
    ),
    (
        "reject cancelling an expired PO",
        {"op": "cancel_po", "po_id": "PO-T1", "reason": "too late"},
        False,
    ),
    (
        "reject releasing an expired allocation",
        {"op": "release_allocation", "allocation_id": "ALLOC-1"},
        False,
    ),
]

CLOCK_VALUE_CHECKS: list[ValueCheck] = [
    ("get_clock reads the set date", {"op": "get_clock"}, {"now": "2026-01-05"}),
    (
        "submit_po with ttl_days 10",
        CLOCK_TTL_SETUP[0],
        {
            "po_id": "PO-T1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RESERVED",
            "total_cost": 50,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
        },
    ),
    (
        "submit_po with ttl_days 3",
        CLOCK_TTL_SETUP[1],
        {
            "po_id": "PO-T2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RESERVED",
            "total_cost": 20,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 4}],
        },
    ),
    (
        "allocate_fair_share with ttl_days 2",
        CLOCK_TTL_SETUP[2],
        {
            "allocation_id": "ALLOC-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "total_allocated_each": 5,
            "allocations": [
                {
                    "store_id": "ST-2",
                    "tier": "STANDARD",
                    "requested_each": 5,
                    "allocated_each": 5,
                }
            ],
        },
    ),
    (
        "advance_clock expires every due reservation in (expires_at, id) order",
        {"op": "advance_clock", "to": "2026-01-20"},
        {
            "now": "2026-01-20",
            "expired_ids": ["ALLOC-1", "PO-T2", "PO-T1"],
            "released_each": 19,
            "refunded_credit": 70,
        },
    ),
    (
        "an expired PO reads back EXPIRED",
        {"op": "get_po", "po_id": "PO-T1"},
        {
            "po_id": "PO-T1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "EXPIRED",
            "total_cost": 50,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
        },
    ),
    (
        "expiry returned every reserved EACH to AVAILABLE",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "quantity_each": 100},
    ),
    (
        "expiry emptied the RESERVED bucket",
        {"op": "get_balance", "bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1", "quantity_each": 0},
    ),
]


VMI_CHECKS: list[Check] = [
    (
        "VMI config replaces the previous one",
        {
            "op": "set_vmi_config",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "dc_id": "DC-1",
            "cover_days": 14,
            "unit_price": 3,
        },
        True,
    ),
    (
        "reject float cover_days",
        {
            "op": "set_vmi_config",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "dc_id": "DC-1",
            "cover_days": 7.0,
            "unit_price": 3,
        },
        False,
    ),
    (
        "reject an unlinked supplier on VMI config",
        {
            "op": "set_vmi_config",
            "supplier_id": "SUP-404",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "dc_id": "DC-1",
            "cover_days": 7,
            "unit_price": 3,
        },
        False,
    ),
    (
        "consumption accumulates on the reported day",
        {
            "op": "report_store_consumption",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "consumed_each": 5,
            "day": "2026-01-10",
        },
        True,
    ),
    (
        "reject zero consumption",
        {
            "op": "report_store_consumption",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "consumed_each": 0,
            "day": "2026-01-10",
        },
        False,
    ),
    (
        "reject a malformed consumption day",
        {
            "op": "report_store_consumption",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "consumed_each": 5,
            "day": "2026-1-1",
        },
        False,
    ),
    (
        "replenish exactly at the consumption cap",
        {
            "op": "vmi_replenish",
            "po_id": "VMI-1",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "quantity": 5,
            "unit": "CASE",
        },
        True,
    ),
    (
        "reject a replenishment above the cap",
        {
            "op": "vmi_replenish",
            "po_id": "VMI-2",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "quantity": 61,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject a duplicate VMI po_id",
        {
            "op": "vmi_replenish",
            "po_id": "VMI-1",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject a replenishment with no VMI config",
        {
            "op": "vmi_replenish",
            "po_id": "VMI-3",
            "supplier_id": "SUP-1",
            "store_id": "ST-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject a replenishment with no consumption in the window",
        {
            "op": "vmi_replenish",
            "po_id": "VMI-4",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "as_of_date": "2026-01-20",
        },
        False,
    ),
    ("VMI PO is readable", {"op": "get_po", "po_id": "VMI-1"}, True),
    (
        "VMI PO can be cancelled",
        {"op": "cancel_po", "po_id": "VMI-1", "reason": "test"},
        True,
    ),
]

VMI_VALUE_CHECKS: list[ValueCheck] = [
    (
        "VMI config echo",
        {
            "op": "set_vmi_config",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "dc_id": "DC-1",
            "cover_days": 7,
            "unit_price": 2,
        },
        {
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "dc_id": "DC-1",
            "cover_days": 7,
            "unit_price": 2,
        },
    ),
    (
        "consumption report totals the day",
        {
            "op": "report_store_consumption",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "consumed_each": 5,
            "day": "2026-01-10",
        },
        {
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "day": "2026-01-10",
            "total_consumed_day_each": 30,
        },
    ),
    (
        "VMI replenishment echoes its capped reservation",
        {
            "op": "vmi_replenish",
            "po_id": "VMI-1",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "CASE",
        },
        {
            "po_id": "VMI-1",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity_each": 24,
            "total_cost": 48,
            "max_replenish_each": 30,
            "status": "RESERVED",
        },
    ),
    (
        "VMI replenishment reserved DC stock",
        {"op": "get_balance", "bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:AVAILABLE", "sku_id": "SKU-1", "quantity_each": 76},
    ),
    (
        "VMI replenishment left the DC RESERVED bucket funded",
        {"op": "get_balance", "bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1"},
        {"bucket": "DC:DC-1:RESERVED", "sku_id": "SKU-1", "quantity_each": 24},
    ),
]

ACTOR_CHECKS: list[Check] = [
    (
        "a store actor submits its own PO",
        {
            "op": "submit_po",
            "po_id": "PO-ACTOR-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        True,
    ),
    (
        "a store actor cannot submit another store's PO",
        {
            "op": "submit_po",
            "po_id": "PO-ACTOR-2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
            "actor": {"type": "STORE", "id": "ST-9"},
        },
        False,
    ),
    (
        "a store actor cannot stock in",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        False,
    ),
    (
        "a store actor cannot register a DC",
        {
            "op": "register_dc",
            "dc_id": "DC-ACTOR-1",
            "name": "Store Owned DC",
            "region": "WEST",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        False,
    ),
    (
        "a WMS actor cannot submit a PO",
        {
            "op": "submit_po",
            "po_id": "PO-ACTOR-3",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
            "actor": {"type": "WMS", "id": "WMS-1"},
        },
        False,
    ),
    (
        "a WMS actor can stock in",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 48,
            "unit": "EACH",
            "actor": {"type": "WMS", "id": "WMS-1"},
        },
        True,
    ),
    (
        "a supplier actor cannot stock in",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-3",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": {"type": "SUPPLIER", "id": "SUP-1"},
        },
        False,
    ),
    (
        "an admin actor registers a DC",
        {
            "op": "register_dc",
            "dc_id": "DC-ACTOR-2",
            "name": "Admin DC",
            "region": "WEST",
            "actor": {"type": "ADMIN", "id": "ADMIN-1"},
        },
        True,
    ),
    (
        "an explicit SYSTEM actor is accepted",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-4",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": {"type": "SYSTEM", "id": "SYS-1"},
        },
        True,
    ),
    (
        "an unknown actor type is rejected",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-5",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": {"type": "ROBOT", "id": "R-1"},
        },
        False,
    ),
    (
        "a malformed actor is rejected",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-6",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": "SYSTEM",
        },
        False,
    ),
    (
        "an actor id must be a non-empty string",
        {
            "op": "stock_in",
            "movement_id": "M-ACTOR-7",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": {"type": "WMS", "id": ""},
        },
        False,
    ),
    (
        "a store actor cancels its own PO",
        {
            "op": "cancel_po",
            "po_id": "PO-ACTOR-1",
            "reason": "store changed its mind",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        True,
    ),
    (
        "an admin submits a second PO",
        {
            "op": "submit_po",
            "po_id": "PO-ACTOR-4",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
            "actor": {"type": "ADMIN", "id": "ADMIN-1"},
        },
        True,
    ),
    (
        "a store actor cannot cancel another store's PO",
        {
            "op": "cancel_po",
            "po_id": "PO-ACTOR-4",
            "reason": "not mine",
            "actor": {"type": "STORE", "id": "ST-9"},
        },
        False,
    ),
    (
        "a store actor cannot ingest a WMS dispatch",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-ACTOR-1",
            "idempotency_key": "KEY-ACTOR-1",
            "po_id": "PO-ACTOR-4",
            "shipment_id": "SHIP-ACTOR-1",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        False,
    ),
    (
        "a WMS actor ingests the dispatch",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-ACTOR-1",
            "idempotency_key": "KEY-ACTOR-1",
            "po_id": "PO-ACTOR-4",
            "shipment_id": "SHIP-ACTOR-1",
            "actor": {"type": "WMS", "id": "WMS-1"},
        },
        True,
    ),
    (
        "a store actor receives its own shipment",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-ACTOR-2",
            "idempotency_key": "KEY-ACTOR-2",
            "po_id": "PO-ACTOR-4",
            "shipment_id": "SHIP-ACTOR-1",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        True,
    ),
    (
        "a supplier actor creates its own supplier PO",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-ACTOR-1",
            "supplier_id": "SUP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "CASE",
            "actor": {"type": "SUPPLIER", "id": "SUP-1"},
        },
        True,
    ),
    (
        "a supplier actor cannot acknowledge another supplier's PO",
        {
            "op": "acknowledge_supplier_po",
            "spo_id": "SPO-ACTOR-1",
            "actor": {"type": "SUPPLIER", "id": "SUP-9"},
        },
        False,
    ),
    (
        "a supplier actor acknowledges its own supplier PO",
        {
            "op": "acknowledge_supplier_po",
            "spo_id": "SPO-ACTOR-1",
            "actor": {"type": "SUPPLIER", "id": "SUP-1"},
        },
        True,
    ),
]


def _fresh_supplier_credit_system() -> Any:
    """Return a fresh PO system with a second supplier, SKU and stocked DC-1."""
    system = _fresh_po_system()
    system.handle(
        {"op": "register_supplier", "supplier_id": "SUP-2", "name": "Supplier Two"}
    )
    system.handle(
        {
            "op": "register_sku",
            "sku_id": "SKU-2",
            "name": "Gadget",
            "supplier_id": "SUP-2",
            "units_per_case": 12,
            "cases_per_pallet": 40,
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-SC-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-2",
            "quantity": 100,
            "unit": "EACH",
        }
    )
    return system


SUPPLIER_CREDIT_CHECKS: list[Check] = [
    (
        "get_supplier_credit reports the store default",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-1"},
        True,
    ),
    (
        "reject an unregistered store's supplier credit",
        {"op": "get_supplier_credit", "store_id": "ST-404", "supplier_id": "SUP-1"},
        False,
    ),
    (
        "reject an unregistered supplier's credit",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-404"},
        False,
    ),
    (
        "reject a float credit limit",
        {
            "op": "set_supplier_credit",
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 60.0,
        },
        False,
    ),
    (
        "reject a store actor setting supplier credit",
        {
            "op": "set_supplier_credit",
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 60,
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        False,
    ),
    (
        "an admin actor sets a supplier credit limit",
        {
            "op": "set_supplier_credit",
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 60,
            "actor": {"type": "ADMIN", "id": "ADMIN-1"},
        },
        True,
    ),
    (
        "a second supplier gets its own limit",
        {
            "op": "set_supplier_credit",
            "store_id": "ST-2",
            "supplier_id": "SUP-2",
            "credit_limit": 40,
        },
        True,
    ),
    (
        "reject a PO that overdraws one supplier's bucket",
        {
            "op": "submit_po",
            "po_id": "PO-SC-X",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [
                {"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"},
                {"sku_id": "SKU-2", "quantity": 10, "unit": "EACH"},
            ],
        },
        False,
    ),
    (
        "submit a PO within both supplier buckets",
        {
            "op": "submit_po",
            "po_id": "PO-SC-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 4,
            "lines": [
                {"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"},
                {"sku_id": "SKU-2", "quantity": 10, "unit": "EACH"},
            ],
        },
        True,
    ),
    (
        "cancel_po refunds every supplier bucket",
        {"op": "cancel_po", "po_id": "PO-SC-1", "reason": "test"},
        True,
    ),
]

SUPPLIER_CREDIT_VALUE_CHECKS: list[ValueCheck] = [
    (
        "a supplier defaults to the store's credit limit",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-1"},
        {
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 1000,
            "credit_used": 0,
            "available_credit": 1000,
        },
    ),
    (
        "set_supplier_credit echoes the override",
        {
            "op": "set_supplier_credit",
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 60,
        },
        {"store_id": "ST-2", "supplier_id": "SUP-1", "credit_limit": 60},
    ),
    (
        "the override leaves another supplier on the store default",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-2"},
        {
            "store_id": "ST-2",
            "supplier_id": "SUP-2",
            "credit_limit": 1000,
            "credit_used": 0,
            "available_credit": 1000,
        },
    ),
    (
        "a multi-supplier PO costs each supplier separately",
        {
            "op": "submit_po",
            "po_id": "PO-SC-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 4,
            "lines": [
                {"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"},
                {"sku_id": "SKU-2", "quantity": 10, "unit": "EACH"},
            ],
        },
        {
            "po_id": "PO-SC-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RESERVED",
            "total_cost": 80,
            "lines": [
                {"sku_id": "SKU-1", "quantity_each": 10},
                {"sku_id": "SKU-2", "quantity_each": 10},
            ],
        },
    ),
    (
        "the overridden bucket shows its own usage",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-1"},
        {
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 60,
            "credit_used": 40,
            "available_credit": 20,
        },
    ),
    (
        "the default bucket shows its own usage",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-2"},
        {
            "store_id": "ST-2",
            "supplier_id": "SUP-2",
            "credit_limit": 1000,
            "credit_used": 40,
            "available_credit": 960,
        },
    ),
    (
        "cancelling refunds the exact buckets charged",
        {"op": "cancel_po", "po_id": "PO-SC-1", "reason": "test"},
        {
            "po_id": "PO-SC-1",
            "status": "CANCELLED",
            "released_each": 20,
            "refunded_credit": 80,
        },
    ),
    (
        "the overridden bucket is empty again",
        {"op": "get_supplier_credit", "store_id": "ST-2", "supplier_id": "SUP-1"},
        {
            "store_id": "ST-2",
            "supplier_id": "SUP-1",
            "credit_limit": 60,
            "credit_used": 0,
            "available_credit": 60,
        },
    ),
]


REGION_CHECKS: list[Check] = [
    (
        "assign ST-2 to its region",
        {"op": "set_store_region", "store_id": "ST-2", "region": "NORTH"},
        True,
    ),
    (
        "reject a store actor assigning a region",
        {
            "op": "set_store_region",
            "store_id": "ST-2",
            "region": "NORTH",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        False,
    ),
    (
        "reject a region assignment for an unknown store",
        {"op": "set_store_region", "store_id": "ST-404", "region": "NORTH"},
        False,
    ),
    (
        "reject an explicit DC outside the store region",
        {
            "op": "submit_po",
            "po_id": "PO-R1",
            "store_id": "ST-2",
            "dc_id": "DC-3",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        False,
    ),
    (
        "reject a non-bool allow_cross_region",
        {
            "op": "submit_po",
            "po_id": "PO-R1",
            "store_id": "ST-2",
            "dc_id": "DC-3",
            "unit_price": 1,
            "allow_cross_region": "true",
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        False,
    ),
    (
        "allow an explicit cross-region DC with consent",
        {
            "op": "submit_po",
            "po_id": "PO-R1",
            "store_id": "ST-2",
            "dc_id": "DC-3",
            "unit_price": 1,
            "allow_cross_region": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        True,
    ),
    (
        "submit a PO at the store's own region DC",
        {
            "op": "submit_po",
            "po_id": "PO-R2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        True,
    ),
    (
        "affinity lists the other region first",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-3", "DC-1"]},
        True,
    ),
    (
        "routing without dc_id skips the other region's DC",
        {
            "op": "submit_po",
            "po_id": "PO-R3",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "affinity limited to the other region",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-3"]},
        True,
    ),
    (
        "reject routing with no DC in the store region",
        {
            "op": "submit_po",
            "po_id": "PO-R4",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 5, "unit": "EACH"}],
        },
        False,
    ),
    (
        "allow_cross_region restores routing outside the region",
        {
            "op": "submit_po",
            "po_id": "PO-R4",
            "store_id": "ST-2",
            "unit_price": 1,
            "allow_cross_region": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject a fair-share allocation into another region",
        {
            "op": "allocate_fair_share",
            "allocation_id": "AL-R1",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "requests": [{"store_id": "ST-2", "quantity": 5, "unit": "EACH"}],
        },
        False,
    ),
    (
        "the rejected allocation reserved nothing",
        {"op": "get_balance", "bucket": "DC:DC-3:RESERVED", "sku_id": "SKU-1"},
        True,
    ),
    (
        "allow the cross-region allocation with consent",
        {
            "op": "allocate_fair_share",
            "allocation_id": "AL-R1",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "allow_cross_region": True,
            "requests": [{"store_id": "ST-2", "quantity": 5, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject an inter-DC transfer that crosses regions",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-REG-X",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "EACH",
        },
        False,
    ),
    (
        "a same-region inter-DC transfer still works",
        {
            "op": "initiate_dc_transfer",
            "transfer_id": "T-REG-1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 2,
            "unit": "EACH",
        },
        True,
    ),
    (
        "initiate a region transfer by an admin actor",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "actor": {"type": "WMS", "id": "WH-1"},
        },
        True,
    ),
    (
        "reject a duplicate region transfer id",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject a region transfer inside one region",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-SAME",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-2",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject a region transfer short of stock",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-OVER",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 1000,
            "unit": "EACH",
        },
        False,
    ),
    (
        "reject a region transfer by a store actor",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-DENIED",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        False,
    ),
    (
        "get_region_summary",
        {"op": "get_region_summary", "region": "NORTH", "sku_id": "SKU-1"},
        True,
    ),
    (
        "get_region_summary of an unknown region reads zero",
        {"op": "get_region_summary", "region": "NOPE", "sku_id": "SKU-1"},
        True,
    ),
    (
        "complete the region transfer",
        {"op": "complete_region_transfer", "transfer_id": "RT-1"},
        True,
    ),
    (
        "reject a second completion",
        {"op": "complete_region_transfer", "transfer_id": "RT-1"},
        False,
    ),
    (
        "reject completing an unknown region transfer",
        {"op": "complete_region_transfer", "transfer_id": "RT-404"},
        False,
    ),
]


REGION_FEFO_CHECKS: list[Check] = [
    (
        "reject a FEFO PO at another region's DC",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-F1",
            "store_id": "ST-2",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-01",
        },
        False,
    ),
    (
        "reject a non-bool allow_cross_region on FEFO reservation",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-F1",
            "store_id": "ST-2",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-01",
            "allow_cross_region": 1,
        },
        False,
    ),
    (
        "allow the cross-region FEFO PO with consent",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-F1",
            "store_id": "ST-2",
            "dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-01",
            "allow_cross_region": True,
        },
        True,
    ),
    (
        "reserve FEFO at the store's own region DC",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-F2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "unit_price": 1,
            "as_of_date": "2026-01-01",
        },
        True,
    ),
]


REGION_FREEZE_CHECKS: list[Check] = [
    (
        "initiate a region transfer that will be frozen at its destination",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-F1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 5,
            "unit": "EACH",
        },
        True,
    ),
    (
        "inject drift at the destination DC",
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-3:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 1,
        },
        True,
    ),
    (
        "reconcile_sku freezes the destination location",
        {"op": "reconcile_sku", "dc_id": "DC-3", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject completion into a frozen destination",
        {"op": "complete_region_transfer", "transfer_id": "RT-F1"},
        False,
    ),
    (
        "reject initiation touching the frozen destination",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-F2",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
        },
        False,
    ),
    (
        "rebuild_projection lifts the destination freeze",
        {"op": "rebuild_projection", "dc_id": "DC-3", "sku_id": "SKU-1"},
        True,
    ),
    (
        "complete the region transfer after the rebuild",
        {"op": "complete_region_transfer", "transfer_id": "RT-F1"},
        True,
    ),
]


REGION_VALUE_CHECKS: list[ValueCheck] = [
    (
        "set_store_region echoes the assignment",
        {"op": "set_store_region", "store_id": "ST-2", "region": "NORTH"},
        {"store_id": "ST-2", "region": "NORTH"},
    ),
    (
        "the region summary totals the region's DCs",
        {"op": "get_region_summary", "region": "NORTH", "sku_id": "SKU-1"},
        {
            "region": "NORTH",
            "sku_id": "SKU-1",
            "dc_available_each": 150,
            "dc_reserved_each": 0,
            "in_transit_outbound_each": 0,
            "in_transit_inbound_each": 0,
        },
    ),
    (
        "initiate a region transfer of 20 EACH",
        {
            "op": "initiate_region_transfer",
            "transfer_id": "RT-S1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "sku_id": "SKU-1",
            "quantity": 20,
            "unit": "EACH",
        },
        {
            "transfer_id": "RT-S1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "from_region": "NORTH",
            "to_region": "SOUTH",
            "sku_id": "SKU-1",
            "quantity_each": 20,
            "status": "IN_TRANSIT",
        },
    ),
    (
        "the source region counts the outbound transit",
        {"op": "get_region_summary", "region": "NORTH", "sku_id": "SKU-1"},
        {
            "region": "NORTH",
            "sku_id": "SKU-1",
            "dc_available_each": 130,
            "dc_reserved_each": 0,
            "in_transit_outbound_each": 20,
            "in_transit_inbound_each": 0,
        },
    ),
    (
        "the destination region counts the inbound transit",
        {"op": "get_region_summary", "region": "SOUTH", "sku_id": "SKU-1"},
        {
            "region": "SOUTH",
            "sku_id": "SKU-1",
            "dc_available_each": 40,
            "dc_reserved_each": 0,
            "in_transit_outbound_each": 0,
            "in_transit_inbound_each": 20,
        },
    ),
    (
        "complete the region transfer",
        {"op": "complete_region_transfer", "transfer_id": "RT-S1"},
        {
            "transfer_id": "RT-S1",
            "from_dc_id": "DC-1",
            "to_dc_id": "DC-3",
            "from_region": "NORTH",
            "to_region": "SOUTH",
            "sku_id": "SKU-1",
            "quantity_each": 20,
            "status": "COMPLETED",
        },
    ),
    (
        "the landed stock is available in the destination region",
        {"op": "get_region_summary", "region": "SOUTH", "sku_id": "SKU-1"},
        {
            "region": "SOUTH",
            "sku_id": "SKU-1",
            "dc_available_each": 60,
            "dc_reserved_each": 0,
            "in_transit_outbound_each": 0,
            "in_transit_inbound_each": 0,
        },
    ),
    (
        "affinity prefers the other region's DC",
        {"op": "set_store_dc_affinity", "store_id": "ST-2", "dc_priority": ["DC-3", "DC-1"]},
        {"store_id": "ST-2", "dc_priority": ["DC-3", "DC-1"]},
    ),
    (
        "routing without dc_id lands on the region's DC",
        {
            "op": "submit_po",
            "po_id": "PO-RF-1",
            "store_id": "ST-2",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        {
            "po_id": "PO-RF-1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RESERVED",
            "total_cost": 10,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
        },
    ),
    (
        "the region summary separates available from reserved",
        {"op": "get_region_summary", "region": "NORTH", "sku_id": "SKU-1"},
        {
            "region": "NORTH",
            "sku_id": "SKU-1",
            "dc_available_each": 120,
            "dc_reserved_each": 10,
            "in_transit_outbound_each": 0,
            "in_transit_inbound_each": 0,
        },
    ),
]


def _fresh_vmi_system() -> Any:
    """Return a system with a VMI config and 25 EACH consumed inside the window."""
    system = _fresh_po_system()
    system.handle({"op": "set_clock", "now": "2026-01-10"})
    system.handle(
        {
            "op": "set_vmi_config",
            "supplier_id": "SUP-1",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "dc_id": "DC-1",
            "cover_days": 7,
            "unit_price": 2,
        }
    )
    # Only the 2026-01-10 report is inside the trailing seven-day window.
    system.handle(
        {
            "op": "report_store_consumption",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "consumed_each": 25,
            "day": "2026-01-10",
        }
    )
    system.handle(
        {
            "op": "report_store_consumption",
            "store_id": "ST-2",
            "sku_id": "SKU-1",
            "consumed_each": 99,
            "day": "2026-01-01",
        }
    )
    return system


def _fresh_clock_system() -> Any:
    """Return a fresh PO system whose business clock is set to 2026-01-05."""
    system = _fresh_po_system()
    system.handle({"op": "set_clock", "now": "2026-01-05"})
    return system


def _fresh_expired_clock_system() -> Any:
    """Return a clock system whose TTL'd reservations were advanced past."""
    system = _fresh_clock_system()
    for request in CLOCK_TTL_SETUP:
        system.handle(request)
    system.handle({"op": "advance_clock", "to": "2026-01-20"})
    return system


def _fresh_frozen_system() -> Any:
    """Return a PO system whose (DC-1, SKU-1) location is frozen by drift."""
    system = _fresh_po_system()
    system.handle(
        {
            "op": "inject_balance_drift",
            "bucket": "DC:DC-1:AVAILABLE",
            "sku_id": "SKU-1",
            "delta_each": 5,
        }
    )
    system.handle({"op": "reconcile_sku", "dc_id": "DC-1", "sku_id": "SKU-1"})
    return system


# `(label, request, expected_code)`: the canonical error every rejection must
# carry, so no operation can drift back to an ad-hoc code.
CodeCheck = tuple[str, dict[str, Any], str]

CANONICAL_CODE_CHECKS: list[CodeCheck] = [
    ("an unknown op is VALIDATION", {"op": "nope"}, "VALIDATION"),
    ("a missing field is VALIDATION", {"op": "get_po"}, "VALIDATION"),
    (
        "a float quantity is VALIDATION",
        {"op": "convert_uom", "sku_id": "SKU-1", "quantity": 2.0, "unit": "CASE"},
        "VALIDATION",
    ),
    ("an unknown PO is NOT_FOUND", {"op": "get_po", "po_id": "PO-404"}, "NOT_FOUND"),
    (
        "a duplicate supplier is CONFLICT",
        {"op": "register_supplier", "supplier_id": "SUP-1", "name": "Acme"},
        "CONFLICT",
    ),
    (
        "overdrawing the DC is INSUFFICIENT_STOCK",
        {
            "op": "stock_out",
            "movement_id": "M-CODE-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 100000,
            "unit": "EACH",
        },
        "INSUFFICIENT_STOCK",
    ),
    (
        "a zero-credit store is INSUFFICIENT_CREDIT",
        {
            "op": "submit_po",
            "po_id": "PO-CODE-1",
            "store_id": "ST-1",
            "dc_id": "DC-1",
            "unit_price": 1000,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        "INSUFFICIENT_CREDIT",
    ),
    (
        "a WMS actor acking the outbox is FORBIDDEN",
        {"op": "ack_outbox", "seq": 1, "actor": {"type": "WMS", "id": "WMS-1"}},
        "FORBIDDEN",
    ),
]

FROZEN_CODE_CHECKS: list[CodeCheck] = [
    (
        "a frozen (dc, sku) location is FROZEN",
        {
            "op": "submit_po",
            "po_id": "PO-CODE-2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        "FROZEN",
    ),
]

INVALID_STATE_CODE_CHECKS: list[CodeCheck] = [
    (
        "dispatch of an already dispatched PO is INVALID_STATE",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-D2",
            "idempotency_key": "IDK-D2",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        },
        "INVALID_STATE",
    ),
]

DISPATCH_CONFLICT_CODE_CHECKS: list[CodeCheck] = [
    (
        "a seen idempotency_key under a new event_id is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-D9",
            "idempotency_key": "IDK-D1",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
    (
        "a seen event_id under a new idempotency_key is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-D1",
            "idempotency_key": "IDK-D9",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
    (
        "a replay with another shipment_id is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-D1",
            "idempotency_key": "IDK-D1",
            "po_id": "PO-1",
            "shipment_id": "SHP-D9",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
    (
        "a replay with another po_id is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_wms_dispatch",
            "event_id": "EVT-D1",
            "idempotency_key": "IDK-D1",
            "po_id": "PO-404",
            "shipment_id": "SHP-D1",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
]

STORE_RECEIPT_CONFLICT_CODE_CHECKS: list[CodeCheck] = [
    (
        "a receipt reusing a seen idempotency_key is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-S9",
            "idempotency_key": "IDK-S1",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
    (
        "a receipt reusing a seen event_id is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-S1",
            "idempotency_key": "IDK-S9",
            "po_id": "PO-1",
            "shipment_id": "SHP-D1",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
    (
        "a receipt replay with another shipment_id is IDEMPOTENCY_CONFLICT",
        {
            "op": "ingest_store_receipt",
            "event_id": "EVT-S1",
            "idempotency_key": "IDK-S1",
            "po_id": "PO-1",
            "shipment_id": "SHP-D9",
        },
        "IDEMPOTENCY_CONFLICT",
    ),
]


POLICY_CHECKS: list[Check] = [
    (
        "place_order reserves a covered order under the default policy",
        {
            "op": "place_order",
            "po_id": "PO-P1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        True,
    ),
    (
        "place_order rejects a short order under ALL_OR_NOTHING",
        {
            "op": "place_order",
            "po_id": "PO-P2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 200, "unit": "EACH"}],
        },
        False,
    ),
    (
        "place_order splits a short order under an explicit SPLIT_ALLOWED policy",
        {
            "op": "place_order",
            "po_id": "PO-P3",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 200, "unit": "EACH"}],
            "policy": "SPLIT_ALLOWED",
        },
        True,
    ),
    (
        "place_order rejects an unknown policy",
        {
            "op": "place_order",
            "po_id": "PO-P4",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "policy": "NOT_A_POLICY",
        },
        False,
    ),
    (
        "place_order under FEFO_STRICT is rejected with no lots and no clock",
        {
            "op": "place_order",
            "po_id": "PO-P5",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "policy": "FEFO_STRICT",
        },
        False,
    ),
    (
        "set_allocation_policy makes a DC FEFO_STRICT",
        {"op": "set_allocation_policy", "scope": "DC:DC-1", "policy": "FEFO_STRICT"},
        True,
    ),
    (
        "place_order resolves the DC's FEFO_STRICT policy and rejects without lots",
        {
            "op": "place_order",
            "po_id": "PO-P6",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
        },
        False,
    ),
]

POLICY_VALUE_CHECKS: list[ValueCheck] = [
    (
        "the default global allocation policy is ALL_OR_NOTHING",
        {"op": "get_allocation_policy", "scope": "GLOBAL"},
        {"scope": "GLOBAL", "policy": "ALL_OR_NOTHING"},
    ),
    (
        "a DC without an override resolves to the global policy",
        {"op": "get_allocation_policy", "scope": "DC:DC-1"},
        {"scope": "DC:DC-1", "policy": "ALL_OR_NOTHING"},
    ),
    (
        "set_allocation_policy stores a DC override",
        {
            "op": "set_allocation_policy",
            "scope": "DC:DC-1",
            "policy": "SPLIT_ALLOWED",
        },
        {"scope": "DC:DC-1", "policy": "SPLIT_ALLOWED"},
    ),
    (
        "the DC override wins over the global policy",
        {"op": "get_allocation_policy", "scope": "DC:DC-1"},
        {"scope": "DC:DC-1", "policy": "SPLIT_ALLOWED"},
    ),
    (
        "set_allocation_policy stores the global policy",
        {"op": "set_allocation_policy", "scope": "GLOBAL", "policy": "FEFO_STRICT"},
        {"scope": "GLOBAL", "policy": "FEFO_STRICT"},
    ),
    (
        "a DC override still wins over a new global policy",
        {"op": "get_allocation_policy", "scope": "DC:DC-1"},
        {"scope": "DC:DC-1", "policy": "SPLIT_ALLOWED"},
    ),
    (
        "set_allocation_policy restores the global policy",
        {"op": "set_allocation_policy", "scope": "GLOBAL", "policy": "ALL_OR_NOTHING"},
        {"scope": "GLOBAL", "policy": "ALL_OR_NOTHING"},
    ),
    (
        "place_order reports the policy it applied",
        {
            "op": "place_order",
            "po_id": "PO-V1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
            "policy": "ALL_OR_NOTHING",
        },
        {
            "po_id": "PO-V1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RESERVED",
            "total_cost": 10,
            "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
            "policy_applied": "ALL_OR_NOTHING",
        },
    ),
]

POLICY_CODE_CHECKS: list[CodeCheck] = [
    (
        "get_allocation_policy rejects an unknown DC",
        {"op": "get_allocation_policy", "scope": "DC:DC-404"},
        "NOT_FOUND",
    ),
    (
        "set_allocation_policy rejects an unknown DC",
        {
            "op": "set_allocation_policy",
            "scope": "DC:DC-404",
            "policy": "ALL_OR_NOTHING",
        },
        "NOT_FOUND",
    ),
    (
        "set_allocation_policy rejects an unknown policy",
        {
            "op": "set_allocation_policy",
            "scope": "GLOBAL",
            "policy": "NOT_A_POLICY",
        },
        "VALIDATION",
    ),
    (
        "set_allocation_policy rejects a malformed scope",
        {
            "op": "set_allocation_policy",
            "scope": "dc:DC-1",
            "policy": "ALL_OR_NOTHING",
        },
        "VALIDATION",
    ),
    (
        "place_order rejects a store actor ordering for another store",
        {
            "op": "place_order",
            "po_id": "PO-F1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "lines": [{"sku_id": "SKU-1", "quantity": 1, "unit": "EACH"}],
            "actor": {"type": "STORE", "id": "ST-1"},
        },
        "FORBIDDEN",
    ),
    (
        "set_allocation_policy rejects a store actor",
        {
            "op": "set_allocation_policy",
            "scope": "GLOBAL",
            "policy": "SPLIT_ALLOWED",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        "FORBIDDEN",
    ),
]


def _fresh_lifecycle_system() -> Any:
    """Return a fresh PO system with SKU-1 retired and two stocked substitutes."""
    system = _fresh_po_system()
    system.handle(
        {"op": "register_supplier", "supplier_id": "SUP-2", "name": "Other Co"}
    )
    for sku_id, supplier_id in (("SKU-2", "SUP-2"), ("SKU-3", "SUP-1")):
        system.handle(
            {
                "op": "register_sku",
                "sku_id": sku_id,
                "name": f"{sku_id} Widget",
                "supplier_id": supplier_id,
                "units_per_case": 10,
                "cases_per_pallet": 10,
            }
        )
    for movement_id, sku_id, quantity in (
        ("M-LC-1", "SKU-2", 20),
        ("M-LC-2", "SKU-3", 5),
    ):
        system.handle(
            {
                "op": "stock_in",
                "movement_id": movement_id,
                "dc_id": "DC-1",
                "sku_id": sku_id,
                "quantity": quantity,
                "unit": "EACH",
            }
        )
    system.handle(
        {
            "op": "set_substitution",
            "sku_id": "SKU-1",
            "substitutes": [
                {"sku_id": "SKU-2", "ratio": 2},
                {"sku_id": "SKU-3", "ratio": 1},
            ],
        }
    )
    system.handle(
        {
            "op": "discontinue_sku",
            "sku_id": "SKU-1",
            "replacement_sku_id": "SKU-2",
        }
    )
    return system


LIFECYCLE_CHECKS: list[Check] = [
    (
        "reject a second discontinuation",
        {"op": "discontinue_sku", "sku_id": "SKU-1"},
        False,
    ),
    (
        "discontinue_sku accepts a fresh SKU without a replacement",
        {"op": "discontinue_sku", "sku_id": "SKU-3"},
        True,
    ),
    (
        "reject a new PO for a discontinued SKU",
        {
            "op": "submit_po",
            "po_id": "PO-L1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        False,
    ),
    (
        "submit_po substitutes a discontinued SKU",
        {
            "op": "submit_po",
            "po_id": "PO-L2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "allow_substitution": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        True,
    ),
    (
        "reject a supplier PO for a discontinued SKU",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-L1",
            "supplier_id": "SUP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "CASE",
        },
        False,
    ),
    (
        "reject a FEFO PO for a discontinued SKU",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-L3",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "unit_price": 1,
        },
        False,
    ),
    (
        "get_substitutable_atp",
        {"op": "get_substitutable_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
]

LIFECYCLE_VALUE_CHECKS: list[ValueCheck] = [
    (
        "get_substitutable_atp sums direct and substitute equivalents",
        {"op": "get_substitutable_atp", "dc_id": "DC-1", "sku_id": "SKU-1"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "direct_available_each": 0,
            "substitute_available_equiv_each": 15,
            "total_available_equiv_each": 15,
        },
    ),
    (
        "submit_po with substitution reports the reserved substitute",
        {
            "op": "submit_po",
            "po_id": "PO-LV1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "allow_substitution": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        {
            "po_id": "PO-LV1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "status": "RESERVED",
            "total_cost": 50,
            "lines": [{"sku_id": "SKU-2", "quantity_each": 20}],
            "substitutions": [
                {
                    "original_sku_id": "SKU-1",
                    "substitute_sku_id": "SKU-2",
                    "original_equiv_each": 10,
                    "substitute_each": 20,
                }
            ],
        },
    ),
]

LIFECYCLE_CODE_CHECKS: list[CodeCheck] = [
    (
        "submit_po rejects a discontinued SKU",
        {
            "op": "submit_po",
            "po_id": "PO-LC1",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 5,
            "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
        },
        "INVALID_STATE",
    ),
    (
        "create_supplier_po rejects a discontinued SKU",
        {
            "op": "create_supplier_po",
            "spo_id": "SPO-LC1",
            "supplier_id": "SUP-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "CASE",
        },
        "INVALID_STATE",
    ),
    (
        "reserve_fefo_po rejects a discontinued SKU",
        {
            "op": "reserve_fefo_po",
            "po_id": "PO-LC2",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 1,
            "unit": "EACH",
            "unit_price": 1,
        },
        "INVALID_STATE",
    ),
    (
        "discontinue_sku rejects an already discontinued SKU",
        {"op": "discontinue_sku", "sku_id": "SKU-1"},
        "INVALID_STATE",
    ),
    (
        "discontinue_sku rejects a self replacement",
        {
            "op": "discontinue_sku",
            "sku_id": "SKU-2",
            "replacement_sku_id": "SKU-2",
        },
        "VALIDATION",
    ),
    (
        "set_substitution rejects an empty list",
        {"op": "set_substitution", "sku_id": "SKU-2", "substitutes": []},
        "VALIDATION",
    ),
    (
        "set_substitution rejects a float ratio",
        {
            "op": "set_substitution",
            "sku_id": "SKU-2",
            "substitutes": [{"sku_id": "SKU-3", "ratio": 2.0}],
        },
        "VALIDATION",
    ),
    (
        "set_substitution rejects an unknown substitute",
        {
            "op": "set_substitution",
            "sku_id": "SKU-2",
            "substitutes": [{"sku_id": "SKU-404", "ratio": 1}],
        },
        "NOT_FOUND",
    ),
    (
        "set_substitution rejects a discontinued substitute",
        {
            "op": "set_substitution",
            "sku_id": "SKU-2",
            "substitutes": [{"sku_id": "SKU-1", "ratio": 1}],
        },
        "INVALID_STATE",
    ),
    (
        "submit_po rejects substitution it cannot cover",
        {
            "op": "submit_po",
            "po_id": "PO-LC3",
            "store_id": "ST-2",
            "dc_id": "DC-1",
            "unit_price": 1,
            "allow_substitution": True,
            "lines": [{"sku_id": "SKU-1", "quantity": 100, "unit": "EACH"}],
        },
        "INSUFFICIENT_STOCK",
    ),
    (
        "discontinue_sku rejects a store actor",
        {
            "op": "discontinue_sku",
            "sku_id": "SKU-2",
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        "FORBIDDEN",
    ),
]


def _fresh_bin_system() -> Any:
    """Return a fresh PO system with SKU-2 (plus one lot) and three DC-1 bins."""
    system = _fresh_po_system()
    system.handle(
        {
            "op": "register_sku",
            "sku_id": "SKU-2",
            "name": "SKU-2 Widget",
            "supplier_id": "SUP-1",
            "units_per_case": 10,
            "cases_per_pallet": 10,
        }
    )
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-BIN-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-2",
            "quantity": 40,
            "unit": "EACH",
        }
    )
    system.handle(
        {
            "op": "receive_lot",
            "lot_id": "LOT-BIN-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-2",
            "quantity": 5,
            "unit": "EACH",
            "expiry_date": "2027-01-01",
        }
    )
    for bin_id, zone, capacity_each in (
        ("B-2", "ZONE-B", 60),
        ("B-1", "ZONE-A", 60),
        ("B-3", "ZONE-C", 200),
    ):
        system.handle(
            {
                "op": "register_bin",
                "dc_id": "DC-1",
                "bin_id": bin_id,
                "zone": zone,
                "capacity_each": capacity_each,
            }
        )
    return system


# The put-aways and stock-out that both the bin value and code checks assume:
# 100 SKU-1 and 45 SKU-2 available at DC-1, then 30 SKU-1 in B-2, 20 SKU-1 in
# B-1, 25 SKU-2 in B-3 and a 25 EACH stock-out that empties B-1 first and takes
# the remaining 5 from B-2.
BIN_SETUP_REQUESTS: list[dict[str, Any]] = [
    {
        "op": "put_away",
        "dc_id": "DC-1",
        "bin_id": "B-2",
        "sku_id": "SKU-1",
        "quantity_each": 30,
    },
    {
        "op": "put_away",
        "dc_id": "DC-1",
        "bin_id": "B-1",
        "sku_id": "SKU-1",
        "quantity_each": 20,
    },
    {
        "op": "put_away",
        "dc_id": "DC-1",
        "bin_id": "B-3",
        "sku_id": "SKU-2",
        "quantity_each": 25,
        "lot_id": "LOT-BIN-1",
    },
    {
        "op": "stock_out",
        "movement_id": "M-BIN-2",
        "dc_id": "DC-1",
        "sku_id": "SKU-1",
        "quantity": 25,
        "unit": "EACH",
    },
]


def _fresh_bin_value_system() -> Any:
    """Return a fresh bin system with the shared put-aways and stock-out applied."""
    system = _fresh_bin_system()
    for request in BIN_SETUP_REQUESTS:
        system.handle(request)
    return system


BIN_CHECKS: list[Check] = [
    (
        "reject duplicate bin",
        {
            "op": "register_bin",
            "dc_id": "DC-1",
            "bin_id": "B-1",
            "zone": "ZONE-A",
            "capacity_each": 10,
        },
        False,
    ),
    (
        "register_bin rejects an unknown DC",
        {
            "op": "register_bin",
            "dc_id": "DC-404",
            "bin_id": "B-9",
            "zone": "ZONE-Z",
            "capacity_each": 10,
        },
        False,
    ),
    (
        "register_bin rejects a float capacity",
        {
            "op": "register_bin",
            "dc_id": "DC-1",
            "bin_id": "B-8",
            "zone": "ZONE-Z",
            "capacity_each": 10.0,
        },
        False,
    ),
    (
        "put_away 30 SKU-1 into B-2",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-2",
            "sku_id": "SKU-1",
            "quantity_each": 30,
        },
        True,
    ),
    (
        "put_away 20 SKU-1 into B-1",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-1",
            "sku_id": "SKU-1",
            "quantity_each": 20,
        },
        True,
    ),
    (
        "reject put_away over bin capacity",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-1",
            "sku_id": "SKU-1",
            "quantity_each": 50,
        },
        False,
    ),
    (
        "reject put_away over unassigned stock",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-3",
            "sku_id": "SKU-1",
            "quantity_each": 51,
        },
        False,
    ),
    (
        "reject put_away for an unknown bin",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-404",
            "sku_id": "SKU-1",
            "quantity_each": 1,
        },
        False,
    ),
    (
        "reject put_away with a float quantity",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-2",
            "sku_id": "SKU-1",
            "quantity_each": 2.0,
        },
        False,
    ),
    (
        "put_away 25 SKU-2 into B-3 with its lot",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-3",
            "sku_id": "SKU-2",
            "quantity_each": 25,
            "lot_id": "LOT-BIN-1",
        },
        True,
    ),
    (
        "reject put_away with an unknown lot",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-3",
            "sku_id": "SKU-2",
            "quantity_each": 1,
            "lot_id": "LOT-404",
        },
        False,
    ),
    (
        "reject put_away with a lot of another SKU",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-3",
            "sku_id": "SKU-1",
            "quantity_each": 1,
            "lot_id": "LOT-BIN-1",
        },
        False,
    ),
    (
        "reject put_away for an unknown SKU",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-3",
            "sku_id": "SKU-404",
            "quantity_each": 1,
        },
        False,
    ),
    (
        "stock_out draws the named bins down first",
        {
            "op": "stock_out",
            "movement_id": "M-BIN-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 25,
            "unit": "EACH",
        },
        True,
    ),
    (
        "get_dc_bins_summary after the stock-out",
        {"op": "get_dc_bins_summary", "dc_id": "DC-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "get_bin_balance of a drained bin",
        {"op": "get_bin_balance", "dc_id": "DC-1", "bin_id": "B-1", "sku_id": "SKU-1"},
        True,
    ),
    (
        "reject get_bin_balance for an unknown bin",
        {
            "op": "get_bin_balance",
            "dc_id": "DC-1",
            "bin_id": "B-404",
            "sku_id": "SKU-1",
        },
        False,
    ),
]

BIN_VALUE_CHECKS: list[ValueCheck] = [
    (
        "get_dc_bins_summary splits available stock into bins and unassigned",
        {"op": "get_dc_bins_summary", "dc_id": "DC-1", "sku_id": "SKU-1"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "total_available_each": 75,
            "assigned_each": 25,
            "unassigned_each": 50,
            "bins": [{"bin_id": "B-2", "zone": "ZONE-B", "quantity_each": 25}],
        },
    ),
    (
        "get_bin_balance reports the holding and remaining capacity",
        {"op": "get_bin_balance", "dc_id": "DC-1", "bin_id": "B-2", "sku_id": "SKU-1"},
        {
            "dc_id": "DC-1",
            "bin_id": "B-2",
            "sku_id": "SKU-1",
            "quantity_each": 25,
            "capacity_each": 60,
            "available_capacity_each": 35,
        },
    ),
    (
        "get_bin_balance of an emptied bin",
        {"op": "get_bin_balance", "dc_id": "DC-1", "bin_id": "B-1", "sku_id": "SKU-1"},
        {
            "dc_id": "DC-1",
            "bin_id": "B-1",
            "sku_id": "SKU-1",
            "quantity_each": 0,
            "capacity_each": 60,
            "available_capacity_each": 60,
        },
    ),
    (
        "get_dc_bins_summary keeps each SKU's assignment separate",
        {"op": "get_dc_bins_summary", "dc_id": "DC-1", "sku_id": "SKU-2"},
        {
            "dc_id": "DC-1",
            "sku_id": "SKU-2",
            "total_available_each": 45,
            "assigned_each": 25,
            "unassigned_each": 20,
            "bins": [{"bin_id": "B-3", "zone": "ZONE-C", "quantity_each": 25}],
        },
    ),
    (
        "put_away reports the bin total and the unassigned remainder",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-2",
            "sku_id": "SKU-1",
            "quantity_each": 5,
        },
        {
            "dc_id": "DC-1",
            "bin_id": "B-2",
            "sku_id": "SKU-1",
            "quantity_each": 5,
            "bin_total_each": 30,
            "unassigned_each": 45,
        },
    ),
    (
        "register_bin echoes the stored bin",
        {
            "op": "register_bin",
            "dc_id": "DC-1",
            "bin_id": "B-9",
            "zone": "ZONE-Z",
            "capacity_each": 15,
        },
        {
            "dc_id": "DC-1",
            "bin_id": "B-9",
            "zone": "ZONE-Z",
            "capacity_each": 15,
        },
    ),
]

BIN_CODE_CHECKS: list[CodeCheck] = [
    (
        "a repeated bin id is a conflict",
        {
            "op": "register_bin",
            "dc_id": "DC-1",
            "bin_id": "B-1",
            "zone": "ZONE-A",
            "capacity_each": 10,
        },
        "CONFLICT",
    ),
    (
        "a bin in an unknown DC is not found",
        {
            "op": "register_bin",
            "dc_id": "DC-404",
            "bin_id": "B-9",
            "zone": "ZONE-Z",
            "capacity_each": 10,
        },
        "NOT_FOUND",
    ),
    (
        "a put-away into an unknown bin is not found",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-404",
            "sku_id": "SKU-1",
            "quantity_each": 1,
        },
        "NOT_FOUND",
    ),
    (
        "a put-away over the bin capacity is a validation failure",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-2",
            "sku_id": "SKU-1",
            "quantity_each": 100,
        },
        "VALIDATION",
    ),
    (
        "a put-away over the unassigned stock is insufficient stock",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-3",
            "sku_id": "SKU-1",
            "quantity_each": 51,
        },
        "INSUFFICIENT_STOCK",
    ),
    (
        "a store actor may not put away stock",
        {
            "op": "put_away",
            "dc_id": "DC-1",
            "bin_id": "B-1",
            "sku_id": "SKU-1",
            "quantity_each": 1,
            "actor": {"type": "STORE", "id": "ST-2"},
        },
        "FORBIDDEN",
    ),
    (
        "a WMS actor may not register a bin",
        {
            "op": "register_bin",
            "dc_id": "DC-1",
            "bin_id": "B-7",
            "zone": "ZONE-A",
            "capacity_each": 10,
            "actor": {"type": "WMS", "id": "WMS-1"},
        },
        "FORBIDDEN",
    ),
]


def _fresh_query_system() -> Any:
    """Return a fresh PO system with two priced POs for the query checks."""
    system = _fresh_po_system()
    for po_id, unit_price in (("PO-1", 5), ("PO-2", 2)):
        system.handle(
            {
                "op": "submit_po",
                "po_id": po_id,
                "store_id": "ST-2",
                "dc_id": "DC-1",
                "unit_price": unit_price,
                "lines": [{"sku_id": "SKU-1", "quantity": 10, "unit": "EACH"}],
                "occurred_at": "2026-02-01",
            }
        )
    return system


# The two POs `_fresh_query_system` stores: 10 EACH of SKU-1 at 5 and 2 USD.
QUERY_PO_1: dict[str, Any] = {
    "po_id": "PO-1",
    "store_id": "ST-2",
    "dc_id": "DC-1",
    "status": "RESERVED",
    "total_cost": 50,
    "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
}

QUERY_PO_2: dict[str, Any] = {
    "po_id": "PO-2",
    "store_id": "ST-2",
    "dc_id": "DC-1",
    "status": "RESERVED",
    "total_cost": 20,
    "lines": [{"sku_id": "SKU-1", "quantity_each": 10}],
}

QUERY_VALUE_CHECKS: list[ValueCheck] = [
    (
        "query_pos pages the stored POs by po_id",
        {"op": "query_pos", "limit": 1},
        {"items": [QUERY_PO_1], "next_cursor": "PO-1", "total_matched": 2},
    ),
    (
        "query_pos resumes strictly after the po_id cursor",
        {"op": "query_pos", "limit": 1, "cursor": "PO-1"},
        {"items": [QUERY_PO_2], "next_cursor": None, "total_matched": 2},
    ),
    (
        "query_pos sorts by total_cost and cursors on cost plus po_id",
        {"op": "query_pos", "sort_by": "total_cost", "limit": 1},
        {"items": [QUERY_PO_2], "next_cursor": "20:PO-2", "total_matched": 2},
    ),
    (
        "query_pos resumes strictly after a total_cost cursor",
        {"op": "query_pos", "sort_by": "total_cost", "cursor": "20:PO-2"},
        {"items": [QUERY_PO_1], "next_cursor": None, "total_matched": 2},
    ),
    (
        "query_pos reports no match for an empty status",
        {"op": "query_pos", "status": "DELIVERED"},
        {"items": [], "next_cursor": None, "total_matched": 0},
    ),
    (
        "query_movements pages the ledger by 1-based seq",
        {"op": "query_movements", "cause_op": "stock_in"},
        {
            "items": [
                {
                    "seq": 1,
                    "movement_id": "M-PO-1",
                    "from_bucket": "EXTERNAL_VENDOR",
                    "to_bucket": "DC:DC-1:AVAILABLE",
                    "sku_id": "SKU-1",
                    "quantity_each": 100,
                    "occurred_at": None,
                    "op": "stock_in",
                }
            ],
            "next_cursor": None,
            "total_matched": 1,
        },
    ),
    (
        "query_movements never matches an undated movement by date",
        {
            "op": "query_movements",
            "cause_op": "stock_in",
            "from_date": "2026-01-01",
            "to_date": "2026-12-31",
        },
        {"items": [], "next_cursor": None, "total_matched": 0},
    ),
    (
        "inventory_summary groups DC stock in dc_id order",
        {"op": "inventory_summary", "group_by": "dc"},
        {
            "group_by": "dc",
            "groups": [
                {
                    "dc_id": "DC-1",
                    "available_each": 80,
                    "reserved_each": 20,
                    "staged_each": 0,
                    "quarantine_each": 0,
                }
            ],
        },
    ),
    (
        "inventory_summary groups a region's DC stock and transit",
        {"op": "inventory_summary", "group_by": "region"},
        {
            "group_by": "region",
            "groups": [
                {
                    "region": "NORTH",
                    "available_each": 80,
                    "reserved_each": 20,
                    "in_transit_inbound_each": 0,
                    "in_transit_outbound_each": 0,
                }
            ],
        },
    ),
    (
        "inventory_summary groups one SKU's DC, transit and store stock",
        {"op": "inventory_summary", "group_by": "sku", "sku_id": "SKU-1"},
        {
            "group_by": "sku",
            "groups": [
                {
                    "sku_id": "SKU-1",
                    "dc_available_each": 80,
                    "dc_reserved_each": 20,
                    "in_transit_each": 0,
                    "store_on_hand_each": 0,
                }
            ],
        },
    ),
    (
        "inventory_summary reports no lot group while no lot exists",
        {"op": "inventory_summary", "group_by": "lot"},
        {"group_by": "lot", "groups": []},
    ),
]

QUERY_CODE_CHECKS: list[CodeCheck] = [
    (
        "an unknown query_pos sort key is a validation failure",
        {"op": "query_pos", "sort_by": "store_id"},
        "VALIDATION",
    ),
    (
        "a non-positive query_pos limit is a validation failure",
        {"op": "query_pos", "limit": 0},
        "VALIDATION",
    ),
    (
        "a non-strict-int query_pos limit is a validation failure",
        {"op": "query_pos", "limit": 2.0},
        "VALIDATION",
    ),
    (
        "a malformed total_cost cursor is a validation failure",
        {"op": "query_pos", "sort_by": "total_cost", "cursor": "PO-1"},
        "VALIDATION",
    ),
    (
        "a malformed movement cursor is a validation failure",
        {"op": "query_movements", "cursor": "one"},
        "VALIDATION",
    ),
    (
        "a malformed movement date filter is a validation failure",
        {"op": "query_movements", "from_date": "2026-13-40"},
        "VALIDATION",
    ),
    (
        "an unknown inventory_summary grouping is a validation failure",
        {"op": "inventory_summary", "group_by": "warehouse"},
        "VALIDATION",
    ),
    (
        "an unknown inventory_summary SKU is not found",
        {"op": "inventory_summary", "group_by": "dc", "sku_id": "SKU-404"},
        "NOT_FOUND",
    ),
]


def _fresh_checkpoint_system() -> Any:
    """Return a fresh system holding one saved checkpoint `CP-1`."""
    system = _fresh_system()
    system.handle({"op": "create_checkpoint", "checkpoint_id": "CP-1"})
    return system


CHECKPOINT_VALUE_CHECKS: list[ValueCheck] = [
    (
        "create_checkpoint reports the captured movement and outbox counts",
        {"op": "create_checkpoint", "checkpoint_id": "CP-1"},
        {"checkpoint_id": "CP-1", "movement_count": 0, "outbox_last_seq": 0},
    ),
    (
        "restore_checkpoint reports the reinstated counts",
        {"op": "restore_checkpoint", "checkpoint_id": "CP-1"},
        {"checkpoint_id": "CP-1", "movement_count": 0, "outbox_last_seq": 0},
    ),
]

CHECKPOINT_CODE_CHECKS: list[CodeCheck] = [
    (
        "a repeated checkpoint id is a conflict",
        {"op": "create_checkpoint", "checkpoint_id": "CP-1"},
        "CONFLICT",
    ),
    (
        "an unknown checkpoint is not found",
        {"op": "restore_checkpoint", "checkpoint_id": "CP-404"},
        "NOT_FOUND",
    ),
    (
        "a blank checkpoint id is a validation failure",
        {"op": "create_checkpoint", "checkpoint_id": "   "},
        "VALIDATION",
    ),
    (
        "a non-string checkpoint id is a validation failure",
        {"op": "restore_checkpoint", "checkpoint_id": 7},
        "VALIDATION",
    ),
]


def _fresh_stats_system() -> Any:
    """Return a fresh system holding one stock-in and one stock-out movement."""
    system = _fresh_system()
    system.handle(
        {
            "op": "stock_in",
            "movement_id": "M-STAT-1",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 10,
            "unit": "EACH",
            "occurred_at": "2026-01-01",
        }
    )
    system.handle(
        {
            "op": "stock_out",
            "movement_id": "M-STAT-2",
            "dc_id": "DC-1",
            "sku_id": "SKU-1",
            "quantity": 4,
            "unit": "EACH",
            "occurred_at": "2026-01-02",
        }
    )
    return system


# The two movements `_fresh_stats_system` appends, in append order.
STATS_MOVEMENT_1: dict[str, Any] = {
    "movement_id": "M-STAT-1",
    "from_bucket": "EXTERNAL_VENDOR",
    "to_bucket": "DC:DC-1:AVAILABLE",
    "sku_id": "SKU-1",
    "quantity_each": 10,
}

STATS_MOVEMENT_2: dict[str, Any] = {
    "movement_id": "M-STAT-2",
    "from_bucket": "DC:DC-1:AVAILABLE",
    "to_bucket": "OUTBOUND_CONSUMED",
    "sku_id": "SKU-1",
    "quantity_each": 4,
}

STATS_VALUE_CHECKS: list[ValueCheck] = [
    (
        "get_system_stats counts the entities and both logs",
        {"op": "get_system_stats"},
        {
            "stores_count": 1,
            "dcs_count": 1,
            "skus_count": 1,
            "pos_count": 0,
            "movements_count": 2,
            "outbox_count": 0,
        },
    ),
    (
        "export_ledger_paged pages the ledger in seq order",
        {"op": "export_ledger_paged", "limit": 1},
        {"movements": [STATS_MOVEMENT_1], "next_cursor": "1", "total_movements": 2},
    ),
    (
        "export_ledger_paged resumes strictly after the seq cursor",
        {"op": "export_ledger_paged", "limit": 1, "cursor": "1"},
        {"movements": [STATS_MOVEMENT_2], "next_cursor": None, "total_movements": 2},
    ),
    (
        "export_ledger_paged starts from the beginning for cursor zero",
        {"op": "export_ledger_paged", "limit": 5, "cursor": "0"},
        {
            "movements": [STATS_MOVEMENT_1, STATS_MOVEMENT_2],
            "next_cursor": None,
            "total_movements": 2,
        },
    ),
    (
        "export_ledger_paged reports an empty page past the last movement",
        {"op": "export_ledger_paged", "limit": 5, "cursor": "9"},
        {"movements": [], "next_cursor": None, "total_movements": 2},
    ),
    (
        "get_state_digest reports the canonical snapshot",
        {"op": "get_state_digest"},
        {
            "balances": {"DC:DC-1:AVAILABLE|SKU-1": 6},
            "credit_used": {},
            "po_statuses": {},
            "outbox_count": 0,
            "movement_count": 2,
        },
    ),
]

STATS_CODE_CHECKS: list[CodeCheck] = [
    (
        "a missing export limit is a validation failure",
        {"op": "export_ledger_paged"},
        "VALIDATION",
    ),
    (
        "a zero export limit is a validation failure",
        {"op": "export_ledger_paged", "limit": 0},
        "VALIDATION",
    ),
    (
        "a float export limit is a validation failure",
        {"op": "export_ledger_paged", "limit": 2.0},
        "VALIDATION",
    ),
    (
        "a bool export limit is a validation failure",
        {"op": "export_ledger_paged", "limit": True},
        "VALIDATION",
    ),
    (
        "a non-numeric cursor is a validation failure",
        {"op": "export_ledger_paged", "limit": 1, "cursor": "abc"},
        "VALIDATION",
    ),
    (
        "a negative cursor is a validation failure",
        {"op": "export_ledger_paged", "limit": 1, "cursor": "-1"},
        "VALIDATION",
    ),
    (
        "a non-string cursor is a validation failure",
        {"op": "export_ledger_paged", "limit": 1, "cursor": 1},
        "VALIDATION",
    ),
]


def _run(system: Any, checks: list[Check]) -> int:
    failures = 0
    for label, request, expected_ok in checks:
        response = system.handle(request)
        if response.get("ok") is expected_ok:
            print(f"PASS  {label} -> {response}")
        else:
            failures += 1
            print(f"FAIL  {label} -> {response}")
    return failures


def _run_values(system: Any, checks: list[ValueCheck]) -> int:
    """Verify that a request succeeds and returns exactly the expected data."""
    failures = 0
    for label, request, expected_data in checks:
        response = system.handle(request)
        if response.get("ok") is True and response.get("data") == expected_data:
            print(f"PASS  {label}")
        else:
            failures += 1
            print(f"FAIL  {label} -> {response}")
    return failures


def _run_codes(system: Any, checks: list[CodeCheck]) -> int:
    """Verify that each rejection carries exactly its canonical error code."""
    failures = 0
    for label, request, expected_code in checks:
        response = system.handle(request)
        error = response.get("error") or {}
        if response.get("ok") is False and error.get("code") == expected_code:
            print(f"PASS  {label} -> {expected_code}")
        else:
            failures += 1
            print(f"FAIL  {label} -> {response}")
    return failures


def main() -> int:
    runs: list[tuple[Any, list[Check]]] = [
        (_fresh_system(), MASTER_DATA_CHECKS),
        (_fresh_system(), LEDGER_CHECKS),
        (_fresh_po_system(), PO_CHECKS),
        (_fresh_inbound_system(), INBOUND_CHECKS),
        (_fresh_dispatch_system(), DISPATCH_CHECKS),
        (_fresh_dispatch_system(), STORE_RECEIPT_CHECKS),
        (_fresh_dispatch_system(), OUT_OF_ORDER_RECEIPT_CHECKS),
        (_fresh_po_system(), RECONCILIATION_CHECKS),
        (_fresh_affinity_system(), AFFINITY_CHECKS),
        (_fresh_split_system(), SPLIT_CHECKS),
        (_fresh_transfer_system(), TRANSFER_CHECKS),
        (_fresh_transfer_system(), TRANSFER_FREEZE_CHECKS),
        (_fresh_allocation_system(), ALLOCATION_CHECKS),
        (_fresh_lot_system(), LOT_CHECKS),
        (_fresh_atp_system(), ATP_CHECKS),
        (_fresh_dispatched_po_system(), DISCREPANCY_CHECKS),
        (_fresh_rma_system(), RMA_CHECKS),
        (_fresh_frozen_rma_system(), RMA_FREEZE_CHECKS),
        (_fresh_vendor_pack_system(), VENDOR_PACK_CHECKS),
        (_fresh_clock_system(), CLOCK_CHECKS),
        (_fresh_po_system(), CLOCK_UNSET_CHECKS),
        (_fresh_expired_clock_system(), CLOCK_EXPIRED_CHECKS),
        (_fresh_vmi_system(), VMI_CHECKS),
        (_fresh_po_system(), ACTOR_CHECKS),
        (_fresh_supplier_credit_system(), SUPPLIER_CREDIT_CHECKS),
        (_fresh_region_system(), REGION_CHECKS),
        (_fresh_region_lot_system(), REGION_FEFO_CHECKS),
        (_fresh_region_system(), REGION_FREEZE_CHECKS),
        (_fresh_po_system(), POLICY_CHECKS),
        (_fresh_lifecycle_system(), LIFECYCLE_CHECKS),
        (_fresh_bin_system(), BIN_CHECKS),
    ]
    failures = sum(_run(system, checks) for system, checks in runs)
    total = sum(len(checks) for _, checks in runs)
    value_runs: list[tuple[Any, list[ValueCheck]]] = [
        (_fresh_atp_system(), ATP_VALUE_CHECKS),
        (_fresh_lot_system(), LOT_TRACE_VALUE_CHECKS),
        (_fresh_dispatch_system(), NORMAL_ORDER_VALUE_CHECKS),
        (_fresh_dispatch_system(), OUT_OF_ORDER_VALUE_CHECKS),
        (_fresh_dispatched_po_system(), DISCREPANCY_VALUE_CHECKS),
        (_fresh_dispatched_po_system(), DISCREPANCY_CLEAN_VALUE_CHECKS),
        (_fresh_rma_system(), RMA_VALUE_CHECKS),
        (_fresh_rma_system(), RMA_VENDOR_VALUE_CHECKS),
        (_fresh_clock_system(), CLOCK_VALUE_CHECKS),
        (_fresh_vmi_system(), VMI_VALUE_CHECKS),
        (_fresh_supplier_credit_system(), SUPPLIER_CREDIT_VALUE_CHECKS),
        (_fresh_region_system(), REGION_VALUE_CHECKS),
        (_fresh_po_system(), POLICY_VALUE_CHECKS),
        (_fresh_lifecycle_system(), LIFECYCLE_VALUE_CHECKS),
        (_fresh_bin_value_system(), BIN_VALUE_CHECKS),
        (_fresh_query_system(), QUERY_VALUE_CHECKS),
        (_fresh_system(), CHECKPOINT_VALUE_CHECKS),
        (_fresh_stats_system(), STATS_VALUE_CHECKS),
    ]
    failures += sum(_run_values(system, checks) for system, checks in value_runs)
    total += sum(len(checks) for _, checks in value_runs)
    code_runs: list[tuple[Any, list[CodeCheck]]] = [
        (_fresh_dispatch_system(), CANONICAL_CODE_CHECKS),
        (_fresh_frozen_system(), FROZEN_CODE_CHECKS),
        (_fresh_dispatched_po_system(), INVALID_STATE_CODE_CHECKS),
        (_fresh_dispatched_po_system(), DISPATCH_CONFLICT_CODE_CHECKS),
        (_fresh_rma_system(), STORE_RECEIPT_CONFLICT_CODE_CHECKS),
        (_fresh_po_system(), POLICY_CODE_CHECKS),
        (_fresh_lifecycle_system(), LIFECYCLE_CODE_CHECKS),
        (_fresh_lot_recall_code_system(), LOT_RECALL_CODE_CHECKS),
        (_fresh_bin_value_system(), BIN_CODE_CHECKS),
        (_fresh_query_system(), QUERY_CODE_CHECKS),
        (_fresh_checkpoint_system(), CHECKPOINT_CODE_CHECKS),
        (_fresh_stats_system(), STATS_CODE_CHECKS),
    ]
    failures += sum(_run_codes(system, checks) for system, checks in code_runs)
    total += sum(len(checks) for _, checks in code_runs)
    print(f"\n{total - failures}/{total} smoke checks passed.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
