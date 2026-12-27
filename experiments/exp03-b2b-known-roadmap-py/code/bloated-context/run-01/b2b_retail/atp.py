"""Cross-echelon available-to-promise synthesis from per-echelon records.

Pure functions over immutable snapshots: inbound supplier orders, in-flight
inter-DC transfers, and backorders are summed against lot-adjusted DC stock so
no figure is counted twice and the read model never mutates state.

Module Attributes:
    INBOUND_PO_STATUSES (tuple[str, ...]): Supplier PO statuses still inbound.
    BACKORDERED_STATUS (str): PO status whose quantity is owed to stores.
    IN_TRANSIT_STATUS (str): Transfer status whose stock is on the road.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from b2b_retail.lots import LotView
from b2b_retail.supplier_po import INBOUND_PO_STATUSES

BACKORDERED_STATUS = "BACKORDERED"
IN_TRANSIT_STATUS = "IN_TRANSIT"


@dataclass(frozen=True)
class AtpPosition:
    """Immutable cross-echelon availability position for one DC and SKU."""

    dc_id: str
    sku_id: str
    available_each: int
    reserved_each: int
    inbound_po_each: int
    in_transit_in_each: int
    backordered_each: int
    lots: tuple[LotView, ...]

    def net_atp_each(self) -> int:
        """Compute availability plus inbound supply minus backorders.

        Args:
            None.

        Returns:
            int: Net available-to-promise quantity in EACH.

        Raises:
            None.
        """
        return (
            self.available_each
            + self.inbound_po_each
            + self.in_transit_in_each
            - self.backordered_each
        )

    def to_dict(self) -> dict[str, Any]:
        """Render the position as the public ``get_atp`` payload.

        Args:
            None.

        Returns:
            dict[str, Any]: Availability figures plus the open lot list.

        Raises:
            None.
        """
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "available_each": self.available_each,
            "reserved_each": self.reserved_each,
            "inbound_po_each": self.inbound_po_each,
            "in_transit_in_each": self.in_transit_in_each,
            "backordered_each": self.backordered_each,
            "net_atp_each": self.net_atp_each(),
            "lots": [lot.to_atp_dict() for lot in self.lots],
        }


@dataclass(frozen=True)
class CrossDockAtp:
    """Immutable cross-dock availability position for one DC and SKU.

    Reports the plain available stock next to the two cross-dock buckets and
    keeps ``net_atp_each`` on the same formula as ``AtpPosition`` so staged
    stock is never counted as supply.
    """

    dc_id: str
    sku_id: str
    as_of_date: str
    available_each: int
    staged_each: int
    inbound_dock_each: int
    net_atp_each: int

    def to_dict(self) -> dict[str, Any]:
        """Render the position as the public ``get_cross_dock_atp`` payload.

        Args:
            None.

        Returns:
            dict[str, Any]: Availability figures in API field order.

        Raises:
            None.
        """
        return {
            "dc_id": self.dc_id,
            "sku_id": self.sku_id,
            "as_of_date": self.as_of_date,
            "available_each": self.available_each,
            "staged_each": self.staged_each,
            "inbound_dock_each": self.inbound_dock_each,
            "net_atp_each": self.net_atp_each,
        }


def sum_inbound_po_each(
    supplier_pos: Iterable[dict[str, Any]],
    dc_id: str,
    sku_id: str,
) -> int:
    """Sum outstanding ordered EACH of open supplier POs for one position.

    Args:
        supplier_pos (Iterable[dict[str, Any]]): Supplier PO dictionaries.
        dc_id (str): Target distribution center identifier.
        sku_id (str): SKU identifier.

    Returns:
        int: Integral ``ordered_each - received_each`` total of inbound POs.

    Raises:
        None.
    """
    total = 0
    for spo in supplier_pos:
        if spo["dc_id"] != dc_id or spo["sku_id"] != sku_id:
            continue
        if spo["status"] not in INBOUND_PO_STATUSES:
            continue
        total += spo["ordered_each"] - spo["received_each"]
    return total


def sum_in_transit_in_each(
    transfers: Iterable[dict[str, Any]],
    dc_id: str,
    sku_id: str,
) -> int:
    """Sum the EACH of inter-DC transfers still in flight toward a DC.

    Args:
        transfers (Iterable[dict[str, Any]]): Transfer dictionaries.
        dc_id (str): Destination distribution center identifier.
        sku_id (str): SKU identifier.

    Returns:
        int: Integral quantity inbound at the DC through in-transit transfers.

    Raises:
        None.
    """
    return sum(
        transfer["quantity_each"]
        for transfer in transfers
        if transfer["to_dc_id"] == dc_id
        and transfer["sku_id"] == sku_id
        and transfer["status"] == IN_TRANSIT_STATUS
    )


def sum_backordered_each(
    pos: Iterable[dict[str, Any]],
    dc_id: str,
    sku_id: str,
) -> int:
    """Sum the backordered EACH of one SKU across root and child POs.

    Args:
        pos (Iterable[dict[str, Any]]): Replenishment PO dictionaries.
        dc_id (str): Distribution center identifier of the PO.
        sku_id (str): SKU identifier.

    Returns:
        int: Integral quantity owed to stores on BACKORDERED POs.

    Raises:
        None.
    """
    total = 0
    for po in pos:
        if po["dc_id"] != dc_id or po["status"] != BACKORDERED_STATUS:
            continue
        total += sum(line["quantity_each"] for line in po["lines"] if line["sku_id"] == sku_id)
    return total
