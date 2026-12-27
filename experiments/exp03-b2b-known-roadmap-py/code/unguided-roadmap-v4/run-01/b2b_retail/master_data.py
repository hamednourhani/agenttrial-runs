"""Core master data: suppliers, distribution centres, stores and SKUs."""

from .credit import CreditBook
from .errors import DomainError
from .validation import (
    is_nonempty_str,
    optional_supplier_id,
    require_int,
    require_positive_int,
    require_str,
    require_unit,
)

TIERS = ("FLAGSHIP", "STANDARD", "OUTLET")

_ENTITY_TABLES = {
    "supplier": "suppliers",
    "dc": "dcs",
    "store": "stores",
    "sku": "skus",
}


class MasterData:
    """In-memory registry of master data plus UOM conversion helpers."""

    def __init__(self):
        self.suppliers = {}
        self.dcs = {}
        self.stores = {}
        self.skus = {}
        # Release 10 - per-(store, supplier) credit buckets. Kept apart from
        # the stored entity so the entity dictionary keeps matching the
        # registration payload.
        self.credit = CreditBook(self)
        # Ordered DC affinity per store, used for automatic DC routing.
        self.store_dc_affinity = {}
        # Release 6 - vendor-specific pack sizes keyed by (sku_id, supplier_id).
        self.vendor_packs = {}
        # Release 6 - per-SKU order multiples and per-(sku, supplier) MOQs.
        self.sku_order_multiples = {}
        self.supplier_moqs = {}

    # ------------------------------------------------------------------
    # lookups
    # ------------------------------------------------------------------
    def get_supplier(self, supplier_id):
        supplier = self.suppliers.get(supplier_id)
        if supplier is None:
            raise DomainError("NOT_FOUND", f"unknown supplier_id: {supplier_id}")
        return supplier

    def get_dc(self, dc_id):
        dc = self.dcs.get(dc_id)
        if dc is None:
            raise DomainError("NOT_FOUND", f"unknown dc_id: {dc_id}")
        return dc

    def get_store(self, store_id):
        store = self.stores.get(store_id)
        if store is None:
            raise DomainError("NOT_FOUND", f"unknown store_id: {store_id}")
        return store

    def get_sku(self, sku_id):
        sku = self.skus.get(sku_id)
        if sku is None:
            raise DomainError("NOT_FOUND", f"unknown sku_id: {sku_id}")
        return sku

    # ------------------------------------------------------------------
    # vendor pack resolution & order rules
    # ------------------------------------------------------------------
    def resolve_pack(self, sku, supplier_id=None):
        """Return the effective pack configuration for ``(sku, supplier_id)``.

        ``supplier_id`` of ``None`` means the SKU's default registered pack.
        Otherwise the supplier must be the SKU's default supplier or carry a
        registered vendor pack; anything else is rejected.
        """
        default_pack = {
            "supplier_id": sku["supplier_id"],
            "units_per_case": sku["units_per_case"],
            "cases_per_pallet": sku["cases_per_pallet"],
        }
        if supplier_id is None:
            return default_pack
        if not is_nonempty_str(supplier_id):
            raise DomainError(
                "VALIDATION_ERROR", "supplier_id must be a non-empty string"
            )
        sid = supplier_id.strip()
        if sid == sku["supplier_id"]:
            return default_pack
        pack = self.vendor_packs.get((sku["sku_id"], sid))
        if pack is None:
            raise DomainError(
                "VALIDATION_ERROR",
                f"supplier {sid} does not supply sku {sku['sku_id']}",
            )
        return pack

    def get_order_multiple(self, sku_id):
        """Return the configured order multiple for ``sku_id`` (default 1)."""
        return self.sku_order_multiples.get(sku_id, 1)

    def get_supplier_moq(self, sku_id, supplier_id):
        """Return the configured MOQ for ``(sku_id, supplier_id)`` (default 1)."""
        return self.supplier_moqs.get((sku_id, supplier_id), 1)

    def supplier_moqs_for(self, sku_id):
        """Return the configured ``{supplier_id: moq_each}`` map for a SKU."""
        configured = {
            supplier_id: moq
            for (key_sku, supplier_id), moq in self.supplier_moqs.items()
            if key_sku == sku_id
        }
        return {
            supplier_id: configured[supplier_id]
            for supplier_id in sorted(configured)
        }

    # ------------------------------------------------------------------
    # UOM conversion
    # ------------------------------------------------------------------
    def to_each(self, sku, quantity, unit, supplier_id=None):
        """Convert ``quantity`` of ``unit`` for ``sku`` into integral EACH."""
        if unit not in ("EACH", "CASE", "PALLET"):
            raise DomainError(
                "VALIDATION_ERROR", "unit must be one of EACH, CASE, PALLET"
            )
        pack = self.resolve_pack(sku, supplier_id)
        if unit == "EACH":
            return quantity
        if unit == "CASE":
            return quantity * pack["units_per_case"]
        return quantity * pack["cases_per_pallet"] * pack["units_per_case"]

    def convert_for_sku(self, sku_id, quantity, unit, supplier_id=None):
        """Look up ``sku_id`` and convert the quantity into EACH."""
        sku = self.get_sku(sku_id)
        return self.to_each(sku, quantity, unit, supplier_id=supplier_id)

    # ------------------------------------------------------------------
    # operations
    # ------------------------------------------------------------------
    def register_supplier(self, request):
        supplier_id = require_str(request, "supplier_id")
        name = require_str(request, "name")
        if supplier_id in self.suppliers:
            raise DomainError(
                "DUPLICATE", f"supplier already registered: {supplier_id}"
            )
        entity = {"supplier_id": supplier_id, "name": name}
        self.suppliers[supplier_id] = entity
        return dict(entity)

    def register_dc(self, request):
        dc_id = require_str(request, "dc_id")
        name = require_str(request, "name")
        region = require_str(request, "region")
        if dc_id in self.dcs:
            raise DomainError("DUPLICATE", f"dc already registered: {dc_id}")
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self.dcs[dc_id] = entity
        return dict(entity)

    def register_store(self, request):
        store_id = require_str(request, "store_id")
        name = require_str(request, "name")
        tier = request.get("tier")
        if not isinstance(tier, str) or tier not in TIERS:
            raise DomainError(
                "VALIDATION_ERROR", f"tier must be one of {', '.join(TIERS)}"
            )
        credit_limit = require_int(request, "credit_limit", minimum=0)
        if store_id in self.stores:
            raise DomainError(
                "DUPLICATE", f"store already registered: {store_id}"
            )
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self.stores[store_id] = entity
        return dict(entity)

    def register_sku(self, request):
        sku_id = require_str(request, "sku_id")
        name = require_str(request, "name")
        supplier_id = require_str(request, "supplier_id")
        units_per_case = require_positive_int(request, "units_per_case")
        cases_per_pallet = require_positive_int(request, "cases_per_pallet")
        if sku_id in self.skus:
            raise DomainError("DUPLICATE", f"sku already registered: {sku_id}")
        self.get_supplier(supplier_id)
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self.skus[sku_id] = entity
        return dict(entity)

    def register_vendor_pack(self, request):
        sku_id = require_str(request, "sku_id")
        supplier_id = require_str(request, "supplier_id")
        units_per_case = require_positive_int(request, "units_per_case")
        cases_per_pallet = require_positive_int(request, "cases_per_pallet")
        sku = self.get_sku(sku_id)
        self.get_supplier(supplier_id)
        if (
            supplier_id == sku["supplier_id"]
            or (sku_id, supplier_id) in self.vendor_packs
        ):
            raise DomainError(
                "DUPLICATE",
                f"vendor pack already exists for ({sku_id}, {supplier_id})",
            )
        pack = {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self.vendor_packs[(sku_id, supplier_id)] = pack
        return dict(pack)

    def set_sku_order_rules(self, request):
        sku_id = require_str(request, "sku_id")
        sku = self.get_sku(sku_id)

        has_multiple = "order_multiple_each" in request
        has_supplier = "supplier_id" in request
        has_moq = "moq_each" in request
        if not has_multiple and not (has_supplier and has_moq):
            raise DomainError(
                "VALIDATION_ERROR",
                "must provide order_multiple_each and/or supplier_id + moq_each",
            )
        if has_supplier != has_moq:
            raise DomainError(
                "VALIDATION_ERROR",
                "supplier_id and moq_each must be provided together",
            )

        # Validate everything before applying any state change.
        new_multiple = None
        if has_multiple:
            new_multiple = require_int(
                request, "order_multiple_each", minimum=1
            )
        moq_entry = None
        if has_supplier:
            supplier_id = require_str(request, "supplier_id")
            pack = self.resolve_pack(sku, supplier_id)
            moq_each = require_int(request, "moq_each", minimum=1)
            moq_entry = (pack["supplier_id"], moq_each)

        if new_multiple is not None:
            self.sku_order_multiples[sku_id] = new_multiple
        if moq_entry is not None:
            self.supplier_moqs[(sku_id, moq_entry[0])] = moq_entry[1]

        return {
            "sku_id": sku_id,
            "order_multiple_each": self.get_order_multiple(sku_id),
            "supplier_moqs": self.supplier_moqs_for(sku_id),
        }

    def get_store_affinity(self, store_id):
        """Return the configured DC priority list for ``store_id`` (or None)."""
        return self.store_dc_affinity.get(store_id)

    def set_store_dc_affinity(self, request):
        store_id = require_str(request, "store_id")
        self.get_store(store_id)
        raw_priority = request.get("dc_priority")
        if not isinstance(raw_priority, list) or not raw_priority:
            raise DomainError(
                "VALIDATION_ERROR", "dc_priority must be a non-empty list"
            )
        priority = []
        seen = set()
        for index, item in enumerate(raw_priority):
            label = f"dc_priority[{index}]"
            if not isinstance(item, str) or item.strip() == "":
                raise DomainError(
                    "VALIDATION_ERROR", f"{label} must be a non-empty string"
                )
            dc_id = item.strip()
            if dc_id in seen:
                raise DomainError(
                    "VALIDATION_ERROR", f"duplicate dc_id in dc_priority: {dc_id}"
                )
            self.get_dc(dc_id)
            seen.add(dc_id)
            priority.append(dc_id)
        self.store_dc_affinity[store_id] = priority
        return {"store_id": store_id, "dc_priority": list(priority)}

    def convert_uom(self, request):
        sku_id = require_str(request, "sku_id")
        unit = require_unit(request)
        quantity = require_positive_int(request, "quantity")
        supplier_id = optional_supplier_id(request)
        quantity_each = self.convert_for_sku(
            sku_id, quantity, unit, supplier_id=supplier_id
        )
        return {"sku_id": sku_id, "quantity_each": quantity_each, "unit": "EACH"}

    def get_entity(self, request):
        entity_type = request.get("entity_type")
        if not isinstance(entity_type, str) or entity_type not in _ENTITY_TABLES:
            raise DomainError(
                "VALIDATION_ERROR",
                "entity_type must be one of supplier, dc, store, sku",
            )
        entity_id = require_str(request, "id")
        table = getattr(self, _ENTITY_TABLES[entity_type])
        entity = table.get(entity_id)
        if entity is None:
            raise DomainError(
                "NOT_FOUND", f"unknown {entity_type}: {entity_id}"
            )
        return dict(entity)
