"""Master data registry (Part 1) and strict unit-of-measure conversion."""

from .constants import TIERS, UNITS
from .validation import (
    DomainError,
    optional_str_field,
    require_field,
    require_int_field,
    require_lookup,
    require_non_empty_str,
    require_one_of,
    require_str_field,
    require_unique,
)

# Default rule values applied when a SKU has no explicit configuration.
DEFAULT_ORDER_MULTIPLE_EACH = 1
DEFAULT_MOQ_EACH = 1


def convert_to_each(pack, quantity, unit):
    """Convert a strict-int quantity of ``unit`` into whole EACH units.

    ``pack`` is any mapping carrying ``units_per_case`` and
    ``cases_per_pallet`` (a SKU's default pack or a vendor pack).
    ``unit`` validation lives here so every caller shares one rule set.
    """
    require_one_of(unit, UNITS, "unit")
    if unit == "EACH":
        return quantity
    if unit == "CASE":
        return quantity * pack["units_per_case"]
    return quantity * pack["cases_per_pallet"] * pack["units_per_case"]


class MasterData:
    """Registry of suppliers, distribution centers, stores and SKUs."""

    _ENTITY_REGISTRIES = {
        "supplier": ("_suppliers", "supplier"),
        "dc": ("_dcs", "dc"),
        "store": ("_stores", "store"),
        "sku": ("_skus", "sku"),
    }

    def __init__(self):
        self._suppliers = {}
        self._dcs = {}
        self._stores = {}
        self._skus = {}
        # Store credit is tracked in one bucket per (store_id, supplier_id):
        # the limit charged against is an explicit override, else the store's
        # registered ``credit_limit``.
        self._credit_used = {}
        self._credit_limits = {}
        self._vendor_packs = {}
        self._order_multiples = {}
        self._supplier_moqs = {}

    # ------------------------------------------------------------------
    # Registration operations
    # ------------------------------------------------------------------
    def register_supplier(self, request):
        supplier_id = require_str_field(request, "supplier_id")
        name = require_str_field(request, "name")
        require_unique(self._suppliers, supplier_id, "supplier", "DUPLICATE_SUPPLIER")
        entity = {"supplier_id": supplier_id, "name": name}
        self._suppliers[supplier_id] = entity
        return dict(entity)

    def register_dc(self, request):
        dc_id = require_str_field(request, "dc_id")
        name = require_str_field(request, "name")
        region = require_str_field(request, "region")
        require_unique(self._dcs, dc_id, "dc", "DUPLICATE_DC")
        entity = {"dc_id": dc_id, "name": name, "region": region}
        self._dcs[dc_id] = entity
        return dict(entity)

    def register_store(self, request):
        store_id = require_str_field(request, "store_id")
        name = require_str_field(request, "name")
        tier = require_one_of(require_str_field(request, "tier"), TIERS, "tier")
        credit_limit = require_int_field(request, "credit_limit", minimum=0)
        require_unique(self._stores, store_id, "store", "DUPLICATE_STORE")
        entity = {
            "store_id": store_id,
            "name": name,
            "tier": tier,
            "credit_limit": credit_limit,
        }
        self._stores[store_id] = entity
        return dict(entity)

    def register_sku(self, request):
        sku_id = require_str_field(request, "sku_id")
        name = require_str_field(request, "name")
        supplier_id = require_str_field(request, "supplier_id")
        units_per_case = require_int_field(request, "units_per_case", minimum=1)
        cases_per_pallet = require_int_field(request, "cases_per_pallet", minimum=1)
        require_unique(self._skus, sku_id, "sku", "DUPLICATE_SKU")
        self.require_supplier(supplier_id)
        entity = {
            "sku_id": sku_id,
            "name": name,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._skus[sku_id] = entity
        return dict(entity)

    def register_vendor_pack(self, request):
        sku_id = require_str_field(request, "sku_id")
        supplier_id = require_str_field(request, "supplier_id")
        units_per_case = require_int_field(request, "units_per_case", minimum=1)
        cases_per_pallet = require_int_field(request, "cases_per_pallet", minimum=1)
        sku = self.require_sku(sku_id)
        self.require_supplier(supplier_id)
        if (
            supplier_id == sku["supplier_id"]
            or (sku_id, supplier_id) in self._vendor_packs
        ):
            raise DomainError(
                "DUPLICATE_VENDOR_PACK",
                f"a pack configuration already exists for sku '{sku_id}' "
                f"and supplier '{supplier_id}'",
            )
        pack = {
            "sku_id": sku_id,
            "supplier_id": supplier_id,
            "units_per_case": units_per_case,
            "cases_per_pallet": cases_per_pallet,
        }
        self._vendor_packs[(sku_id, supplier_id)] = pack
        return dict(pack)

    def set_sku_order_rules(self, request):
        sku_id = require_str_field(request, "sku_id")
        sku = self.require_sku(sku_id)
        has_multiple = "order_multiple_each" in request
        supplier_id = optional_str_field(request, "supplier_id")
        has_moq = "moq_each" in request

        if (supplier_id is not None) != has_moq:
            raise DomainError(
                "INVALID_ORDER_RULES",
                "supplier_id and moq_each must be provided together",
            )
        if not has_multiple and supplier_id is None:
            raise DomainError(
                "INVALID_ORDER_RULES",
                "provide order_multiple_each and/or supplier_id with moq_each",
            )

        # Validate everything before mutating either setting.
        order_multiple_each = None
        if has_multiple:
            order_multiple_each = require_int_field(
                request, "order_multiple_each", minimum=1
            )
        moq_each = None
        if supplier_id is not None:
            moq_each = require_int_field(request, "moq_each", minimum=1)
            self.resolve_pack(sku, supplier_id)

        if has_multiple:
            self._order_multiples[sku_id] = order_multiple_each
        if supplier_id is not None:
            self._supplier_moqs.setdefault(sku_id, {})[supplier_id] = moq_each
        return self.sku_order_rules(sku_id)

    # ------------------------------------------------------------------
    # Query / conversion operations
    # ------------------------------------------------------------------
    def convert_uom(self, request):
        sku_id = require_str_field(request, "sku_id")
        quantity = require_int_field(request, "quantity", minimum=1)
        unit = require_field(request, "unit")
        supplier_id = optional_str_field(request, "supplier_id")
        sku = self.require_sku(sku_id)
        pack = self.resolve_pack(sku, supplier_id)
        return {
            "sku_id": sku_id,
            "quantity_each": convert_to_each(pack, quantity, unit),
            "unit": "EACH",
        }

    def get_entity(self, request):
        entity_type = require_str_field(request, "entity_type")
        entity_id = require_str_field(request, "id")
        registration = self._ENTITY_REGISTRIES.get(entity_type)
        if registration is None:
            raise DomainError(
                "INVALID_ENTITY_TYPE",
                f"entity_type must be one of: {', '.join(self._ENTITY_REGISTRIES)}",
            )
        registry_name, label = registration
        entity = require_lookup(getattr(self, registry_name), entity_id, label)
        return dict(entity)

    # ------------------------------------------------------------------
    # Per-supplier store credit policy
    # ------------------------------------------------------------------
    def set_supplier_credit(self, request):
        """Override the credit limit a store has with one supplier."""
        store_id = require_str_field(request, "store_id")
        supplier_id = require_str_field(request, "supplier_id")
        credit_limit = require_int_field(request, "credit_limit", minimum=0)
        self.require_store(store_id)
        self.require_supplier(supplier_id)
        self._credit_limits[(store_id, supplier_id)] = credit_limit
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
        }

    def get_supplier_credit(self, request):
        """Report one bucket's effective limit, used and available credit."""
        store_id = require_str_field(request, "store_id")
        supplier_id = require_str_field(request, "supplier_id")
        self.require_store(store_id)
        self.require_supplier(supplier_id)
        credit_limit = self.supplier_credit_limit(store_id, supplier_id)
        credit_used = self.supplier_credit_used(store_id, supplier_id)
        return {
            "store_id": store_id,
            "supplier_id": supplier_id,
            "credit_limit": credit_limit,
            "credit_used": credit_used,
            "available_credit": credit_limit - credit_used,
        }

    # ------------------------------------------------------------------
    # Internal accessors used by the ledger and workflow services
    # ------------------------------------------------------------------
    def require_supplier(self, supplier_id):
        return require_lookup(self._suppliers, supplier_id, "supplier")

    def require_dc(self, dc_id):
        return require_lookup(self._dcs, dc_id, "dc")

    def require_store(self, store_id):
        return require_lookup(self._stores, store_id, "store")

    def require_sku(self, sku_id):
        return require_lookup(self._skus, sku_id, "sku")

    # ------------------------------------------------------------------
    # Vendor pack resolution and per-SKU order rules
    # ------------------------------------------------------------------
    def resolve_pack(self, sku, supplier_id=None):
        """Return the pack a SKU uses when sourced from ``supplier_id``.

        ``supplier_id`` omitted/``None`` yields the SKU's default pack.  A
        provided supplier must be the SKU's default supplier or carry a
        registered vendor pack for that SKU.
        """
        if supplier_id is None:
            return sku
        vendor_id = require_non_empty_str(supplier_id, "supplier_id")
        if vendor_id == sku["supplier_id"]:
            return sku
        pack = self._vendor_packs.get((sku["sku_id"], vendor_id))
        if pack is None:
            raise DomainError(
                "SUPPLIER_MISMATCH",
                f"sku '{sku['sku_id']}' is not supplied by supplier '{vendor_id}'",
            )
        return pack

    def order_multiple_each(self, sku_id):
        """Configured order multiple for a SKU (defaults to 1 EACH)."""
        return self._order_multiples.get(sku_id, DEFAULT_ORDER_MULTIPLE_EACH)

    def supplier_moq_each(self, sku_id, supplier_id):
        """Configured MOQ for ``(sku_id, supplier_id)`` (defaults to 1 EACH)."""
        return self._supplier_moqs.get(sku_id, {}).get(
            supplier_id, DEFAULT_MOQ_EACH
        )

    def sku_order_rules(self, sku_id):
        """Current order rules for a SKU in their public response shape."""
        return {
            "sku_id": sku_id,
            "order_multiple_each": self.order_multiple_each(sku_id),
            "supplier_moqs": dict(self._supplier_moqs.get(sku_id, {})),
        }

    def require_order_multiple(self, sku_id, quantity_each, name="quantity_each"):
        """Reject an Each quantity that violates a SKU's order multiple."""
        multiple = self.order_multiple_each(sku_id)
        if quantity_each % multiple != 0:
            raise DomainError(
                "ORDER_MULTIPLE_VIOLATION",
                f"{name} {quantity_each} is not a multiple of order_multiple_each "
                f"{multiple} for sku '{sku_id}'",
            )
        return quantity_each

    # ------------------------------------------------------------------
    # Store credit buckets, one per (store_id, supplier_id)
    # ------------------------------------------------------------------
    def supplier_credit_limit(self, store_id, supplier_id):
        """Effective limit of one bucket: explicit override, else store default."""
        override = self._credit_limits.get((store_id, supplier_id))
        if override is not None:
            return override
        return self.require_store(store_id)["credit_limit"]

    def supplier_credit_used(self, store_id, supplier_id):
        """Credit currently charged against one ``(store, supplier)`` bucket."""
        return self._credit_used.get((store_id, supplier_id), 0)

    def store_credit_used(self, store_id):
        """Credit used by ``store_id``, summed over every supplier bucket."""
        return sum(
            used
            for (bucket_store_id, _), used in self._credit_used.items()
            if bucket_store_id == store_id
        )

    def require_credit_available(self, store_id, charges):
        """Shared credit invariant: every touched bucket must fit its charge.

        ``charges`` maps a supplier id to the amount about to be charged, so a
        multi-supplier request is rejected atomically before anything is charged.
        """
        self.require_store(store_id)
        for supplier_id, amount in charges.items():
            limit = self.supplier_credit_limit(store_id, supplier_id)
            used = self.supplier_credit_used(store_id, supplier_id)
            if used + amount > limit:
                raise DomainError(
                    "CREDIT_LIMIT_EXCEEDED",
                    f"store '{store_id}' credit limit would be exceeded by "
                    f"{amount} for supplier '{supplier_id}'",
                )

    def charge_credit(self, store_id, charges):
        """Charge each supplier bucket of ``store_id`` the amount it owes."""
        for supplier_id, amount in charges.items():
            key = (store_id, supplier_id)
            self._credit_used[key] = self._credit_used.get(key, 0) + amount

    def refund_credit(self, store_id, charges):
        """Reverse per-supplier charges, floored at zero; return the refund."""
        refunded = 0
        for supplier_id, amount in charges.items():
            key = (store_id, supplier_id)
            before = self._credit_used.get(key, 0)
            remaining = max(0, before - amount)
            self._credit_used[key] = remaining
            refunded += before - remaining
        return refunded

    def release_store_credit(self, store_id, supplier_id, amount):
        """Refund one bucket and return the store's total credit used."""
        self.refund_credit(store_id, {supplier_id: amount})
        return self.store_credit_used(store_id)
