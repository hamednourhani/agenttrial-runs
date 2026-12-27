"""Per-system in-memory state and its repositories.

All collections are created per instance so separate systems never share data.
The state also owns the per-system business clock, the append-only event
outbox, and the PO reservation metadata repository (expiry dates and FEFO lot
allocations).
"""

from __future__ import annotations

import copy
from typing import Any

from b2b_retail.clock import BusinessClock
from b2b_retail.credit import CreditBuckets
from b2b_retail.idempotency import IdempotencyCache
from b2b_retail.ledger import Ledger
from b2b_retail.outbox import EventOutbox
from b2b_retail.po_reservations import PoReservationRepository
from b2b_retail.projection import BalanceProjection
from b2b_retail.receipts import DiscrepancyReceiptRepository, ShipmentRepository
from b2b_retail.repositories import (
    AllocationRepository,
    LotRepository,
    TransferRepository,
)
from b2b_retail.responses import DomainError
from b2b_retail.rma import RmaRepository
from b2b_retail.vmi import VmiRepository

_ENTITY_TYPES = ("supplier", "dc", "store", "sku")


class SystemState:
    """Holds master data, credit buckets, POs, receipts, and idempotency caches.

    Also owns the per-system inter-DC transfer, fair-share allocation, lot,
    shipment link, discrepancy receipt, RMA, and vendor-managed inventory
    repositories, the PO reservation metadata repository, the append-only event
    outbox, and the business clock so every record stays isolated to one system
    instance.
    """

    def __init__(self) -> None:
        """Create empty repositories, an empty ledger, and its projection.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self.ledger = Ledger()
        self.projection = BalanceProjection(self.ledger)
        self.transfers = TransferRepository()
        self.allocations = AllocationRepository()
        self.lots = LotRepository()
        self.reservations = PoReservationRepository()
        self.clock = BusinessClock()
        self.shipments = ShipmentRepository()
        self.discrepancies = DiscrepancyReceiptRepository()
        self.rmas = RmaRepository()
        self.vmi = VmiRepository()
        self.credit = CreditBuckets()
        self.outbox = EventOutbox()
        self.dispatch_idempotency = IdempotencyCache()
        self.receipt_idempotency = IdempotencyCache()
        self._entities: dict[str, dict[str, dict[str, Any]]] = {
            entity_type: {} for entity_type in _ENTITY_TYPES
        }
        self._frozen: set[tuple[str, str]] = set()
        self._dc_affinity: dict[str, list[str]] = {}
        self._pos: dict[str, dict[str, Any]] = {}
        self._po_unit_prices: dict[str, int] = {}
        self._supplier_pos: dict[str, dict[str, Any]] = {}
        self._grns: dict[str, dict[str, Any]] = {}
        self._vendor_packs: dict[tuple[str, str], dict[str, Any]] = {}
        self._order_multiples: dict[str, int] = {}
        self._supplier_moqs: dict[tuple[str, str], int] = {}

    def save_entity(self, entity_type: str, entity_id: str, entity: dict[str, Any]) -> None:
        """Store a registered master-data entity.

        Args:
            entity_type (str): One of supplier, dc, store, sku.
            entity_id (str): Unique identifier of the entity.
            entity (dict[str, Any]): Public entity dictionary to store.

        Returns:
            None.

        Raises:
            None.
        """
        self._entities[entity_type][entity_id] = copy.deepcopy(entity)

    def get_entity(self, entity_type: str, entity_id: str) -> dict[str, Any] | None:
        """Fetch a master-data entity by type and identifier.

        Args:
            entity_type (str): One of supplier, dc, store, sku.
            entity_id (str): Identifier to look up.

        Returns:
            dict[str, Any] | None: Defensive copy of the entity when present.

        Raises:
            None.
        """
        bucket = self._entities.get(entity_type)
        if bucket is None:
            return None
        entity = bucket.get(entity_id)
        return copy.deepcopy(entity) if entity is not None else None

    def freeze_pair(self, dc_id: str, sku_id: str) -> None:
        """Freeze one distribution center and SKU pair.

        Args:
            dc_id (str): Distribution center identifier.
            sku_id (str): SKU identifier.

        Returns:
            None.

        Raises:
            None.
        """
        self._frozen.add((dc_id, sku_id))

    def unfreeze_pair(self, dc_id: str, sku_id: str) -> None:
        """Lift the freeze on one distribution center and SKU pair.

        Args:
            dc_id (str): Distribution center identifier.
            sku_id (str): SKU identifier.

        Returns:
            None.

        Raises:
            None.
        """
        self._frozen.discard((dc_id, sku_id))

    def is_frozen(self, dc_id: str, sku_id: str) -> bool:
        """Report whether a distribution center and SKU pair is frozen.

        Args:
            dc_id (str): Distribution center identifier.
            sku_id (str): SKU identifier.

        Returns:
            bool: ``True`` when the pair is frozen.

        Raises:
            None.
        """
        return (dc_id, sku_id) in self._frozen

    def set_dc_affinity(self, store_id: str, dc_priority: list[str]) -> None:
        """Replace the DC priority list configured for a store.

        Args:
            store_id (str): Store identifier.
            dc_priority (list[str]): Ordered distribution center identifiers.

        Returns:
            None.

        Raises:
            None.
        """
        self._dc_affinity[store_id] = list(dc_priority)

    def get_dc_affinity(self, store_id: str) -> list[str] | None:
        """Read the DC priority list configured for a store.

        Args:
            store_id (str): Store identifier.

        Returns:
            list[str] | None: Copy of the priority list, or ``None`` when unset.

        Raises:
            None.
        """
        priority = self._dc_affinity.get(store_id)
        return list(priority) if priority is not None else None

    def save_po(self, po: dict[str, Any], unit_price: int) -> None:
        """Store a newly submitted replenishment PO and its unit price.

        The unit price is kept outside the public PO dictionary so ``get_po``
        keeps returning the documented payload shape.

        Args:
            po (dict[str, Any]): PO dictionary including ``po_id``.
            unit_price (int): Integral unit price the PO was created with.

        Returns:
            None.

        Raises:
            None.
        """
        self._pos[po["po_id"]] = copy.deepcopy(po)
        self._po_unit_prices[po["po_id"]] = unit_price

    def po_unit_price(self, po_id: str) -> int:
        """Read the unit price a stored replenishment PO was created with.

        Args:
            po_id (str): Purchase order identifier.

        Returns:
            int: Integral unit price, zero when the PO is unknown.

        Raises:
            None.
        """
        return self._po_unit_prices.get(po_id, 0)

    def update_po(self, po_id: str, changes: dict[str, Any]) -> None:
        """Apply field changes to a stored replenishment PO.

        Args:
            po_id (str): Purchase order identifier.
            changes (dict[str, Any]): Fields to overwrite.

        Returns:
            None.

        Raises:
            DomainError: If the purchase order does not exist.
        """
        if po_id not in self._pos:
            raise DomainError("NOT_FOUND", f"Unknown po: {po_id}")
        self._pos[po_id].update(copy.deepcopy(changes))

    def get_po(self, po_id: str) -> dict[str, Any] | None:
        """Fetch a stored replenishment PO.

        Args:
            po_id (str): Purchase order identifier.

        Returns:
            dict[str, Any] | None: Defensive copy of the PO when present.

        Raises:
            None.
        """
        po = self._pos.get(po_id)
        return copy.deepcopy(po) if po is not None else None

    def list_pos(self) -> list[dict[str, Any]]:
        """List every stored replenishment PO, split roots and children alike.

        Args:
            None.

        Returns:
            list[dict[str, Any]]: Defensive copies of all stored POs.

        Raises:
            None.
        """
        return [copy.deepcopy(po) for po in self._pos.values()]

    def set_po_status(self, po_id: str, status: str) -> None:
        """Update the status of a stored replenishment PO.

        Args:
            po_id (str): Purchase order identifier.
            status (str): New status value.

        Returns:
            None.

        Raises:
            DomainError: If the purchase order does not exist.
        """
        if po_id not in self._pos:
            raise DomainError("NOT_FOUND", f"Unknown po: {po_id}")
        self._pos[po_id]["status"] = status

    def save_supplier_po(self, spo: dict[str, Any]) -> None:
        """Store a newly created supplier PO.

        Args:
            spo (dict[str, Any]): Supplier PO including ``spo_id``.

        Returns:
            None.

        Raises:
            None.
        """
        self._supplier_pos[spo["spo_id"]] = copy.deepcopy(spo)

    def get_supplier_po(self, spo_id: str) -> dict[str, Any] | None:
        """Fetch a stored supplier PO.

        Args:
            spo_id (str): Supplier purchase order identifier.

        Returns:
            dict[str, Any] | None: Defensive copy of the supplier PO when present.

        Raises:
            None.
        """
        spo = self._supplier_pos.get(spo_id)
        return copy.deepcopy(spo) if spo is not None else None

    def list_supplier_pos(self) -> list[dict[str, Any]]:
        """List every stored supplier purchase order.

        Args:
            None.

        Returns:
            list[dict[str, Any]]: Defensive copies of all supplier POs.

        Raises:
            None.
        """
        return [copy.deepcopy(spo) for spo in self._supplier_pos.values()]

    def update_supplier_po(self, spo_id: str, changes: dict[str, Any]) -> None:
        """Apply field changes to a stored supplier PO.

        Args:
            spo_id (str): Supplier purchase order identifier.
            changes (dict[str, Any]): Fields to overwrite.

        Returns:
            None.

        Raises:
            DomainError: If the supplier PO does not exist.
        """
        if spo_id not in self._supplier_pos:
            raise DomainError("NOT_FOUND", f"Unknown supplier po: {spo_id}")
        self._supplier_pos[spo_id].update(changes)

    def grn_exists(self, grn_id: str) -> bool:
        """Report whether a goods-received note identifier was used.

        Args:
            grn_id (str): Goods-received note identifier.

        Returns:
            bool: ``True`` when the identifier already exists.

        Raises:
            None.
        """
        return grn_id in self._grns

    def save_grn(self, grn_id: str, record: dict[str, Any]) -> None:
        """Record a goods-received note.

        Args:
            grn_id (str): Goods-received note identifier.
            record (dict[str, Any]): Receipt details to remember.

        Returns:
            None.

        Raises:
            None.
        """
        self._grns[grn_id] = copy.deepcopy(record)

    def save_vendor_pack(
        self,
        sku_id: str,
        supplier_id: str,
        pack: dict[str, Any],
    ) -> None:
        """Store the pack configuration of one SKU and supplier pair.

        Args:
            sku_id (str): SKU identifier.
            supplier_id (str): Supplier identifier linked to the SKU.
            pack (dict[str, Any]): Pack configuration to remember.

        Returns:
            None.

        Raises:
            None.
        """
        self._vendor_packs[(sku_id, supplier_id)] = copy.deepcopy(pack)

    def get_vendor_pack(self, sku_id: str, supplier_id: str) -> dict[str, Any] | None:
        """Fetch the vendor pack of one SKU and supplier pair.

        Args:
            sku_id (str): SKU identifier.
            supplier_id (str): Supplier identifier.

        Returns:
            dict[str, Any] | None: Defensive copy of the pack, or ``None``.

        Raises:
            None.
        """
        pack = self._vendor_packs.get((sku_id, supplier_id))
        return copy.deepcopy(pack) if pack is not None else None

    def set_order_multiple(self, sku_id: str, multiple: int) -> None:
        """Store the order multiple configured for a SKU.

        Args:
            sku_id (str): SKU identifier.
            multiple (int): Integral order multiple in EACH.

        Returns:
            None.

        Raises:
            None.
        """
        self._order_multiples[sku_id] = multiple

    def get_order_multiple(self, sku_id: str) -> int:
        """Read the order multiple configured for a SKU.

        Args:
            sku_id (str): SKU identifier.

        Returns:
            int: Configured multiple, defaulting to ``1`` when unset.

        Raises:
            None.
        """
        return self._order_multiples.get(sku_id, 1)

    def set_supplier_moq(self, sku_id: str, supplier_id: str, moq: int) -> None:
        """Store the minimum order quantity of one SKU and supplier pair.

        Args:
            sku_id (str): SKU identifier.
            supplier_id (str): Supplier identifier linked to the SKU.
            moq (int): Integral minimum order quantity in EACH.

        Returns:
            None.

        Raises:
            None.
        """
        self._supplier_moqs[(sku_id, supplier_id)] = moq

    def get_supplier_moq(self, sku_id: str, supplier_id: str) -> int:
        """Read the minimum order quantity of one SKU and supplier pair.

        Args:
            sku_id (str): SKU identifier.
            supplier_id (str): Supplier identifier.

        Returns:
            int: Configured MOQ, defaulting to ``1`` when unset.

        Raises:
            None.
        """
        return self._supplier_moqs.get((sku_id, supplier_id), 1)

    def supplier_moqs(self, sku_id: str) -> dict[str, int]:
        """List every configured supplier MOQ of one SKU.

        Args:
            sku_id (str): SKU identifier.

        Returns:
            dict[str, int]: Copy of ``supplier_id -> moq_each`` entries.

        Raises:
            None.
        """
        return {
            supplier_id: moq
            for (pack_sku_id, supplier_id), moq in self._supplier_moqs.items()
            if pack_sku_id == sku_id
        }
