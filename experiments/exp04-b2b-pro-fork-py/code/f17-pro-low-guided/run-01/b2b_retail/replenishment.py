from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .affinity import AffinityRegistry
from .clock import BusinessClock, expires_at_from_ttl
from .contract import (
    ERROR_CONFLICT,
    ERROR_INSUFFICIENT_STOCK,
    ERROR_INVALID_STATE,
    ERROR_NOT_FOUND,
    ERROR_VALIDATION,
    DomainError,
    Handler,
    Request,
)
from .credit import CreditRegistry
from .ledger import MovementRequest, StockLedger, dc_available_bucket, dc_reserved_bucket
from .master_data import MasterData
from .order_rules import OrderRules
from .outbox import EVENT_PO_RESERVED, EventOutbox
from .pricing import BASE_CURRENCY, PricingService, convert_amount
from .reconciliation import FreezeRegistry
from .regions import RegionPolicy, allow_cross_region
from .sku_lifecycle import (
    SkuLifecycleRegistry,
    Substitute,
    Substitution,
    substitute_take_equiv,
)
from .uom import require_unit
from .validation import (
    optional_bool,
    optional_non_negative_int,
    optional_positive_int,
    optional_text,
    require_list,
    require_mapping,
    require_positive_int,
    require_text,
)

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_SHORT_PICKED = "SHORT_PICKED"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"
# POs that can be handed to a WMS dispatch: dock-reserved or cross-docked staging.
DISPATCHABLE_STATUSES: tuple[str, ...] = (PO_STATUS_RESERVED, PO_STATUS_STAGED)


@dataclass(frozen=True)
class PoLineRequest:
    """One requested replenishment line before SKU lookup and aggregation."""

    sku_id: str
    quantity: int
    unit: str
    supplier_id: str | None = None


@dataclass(frozen=True)
class SupplierPart:
    """The part of one PO line that is sourced from a single supplier.

    Each part carries the store-currency `unit_price` it was priced at, so every
    per-supplier charge and refund addresses the exact `(store, supplier)` credit
    bucket at the right price.
    """

    supplier_id: str
    quantity_each: int
    unit_price: int


@dataclass(frozen=True)
class PoLine:
    """One aggregated PO line plus its per-supplier breakdown.

    Lines are aggregated per SKU for reporting, but each line remembers which
    supplier each quantity came from, so every charge and refund addresses the
    exact `(store, supplier)` credit bucket.

    `charge_each` is the line's charge basis: `None` bills its own
    `quantity_each`, while a substitute line bills the original-equivalent EACH
    it covers at the original unit price.
    """

    sku_id: str
    parts: tuple[SupplierPart, ...]
    charge_each: int | None = None

    @classmethod
    def single(
        cls, sku_id: str, supplier_id: str, quantity_each: int, unit_price: int
    ) -> PoLine:
        """A line sourced entirely from one supplier at one unit price."""
        return cls(
            sku_id=sku_id,
            parts=(SupplierPart(supplier_id, quantity_each, unit_price),),
        )

    @property
    def quantity_each(self) -> int:
        return sum(part.quantity_each for part in self.parts)

    def to_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "quantity_each": self.quantity_each}


@dataclass(frozen=True)
class PurchaseOrder:
    po_id: str
    store_id: str
    dc_id: str
    status: str
    # `total_cost` is the base-currency (USD) cost: `base_total_cost`.
    total_cost: int
    lines: tuple[PoLine, ...]
    currency: str
    original_total_cost: int
    base_currency: str
    base_total_cost: int
    fx_rate_ppm: int
    children: tuple[str, ...] = ()
    shipment_id: str | None = None
    pending_shipment_id: str | None = None
    expires_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "lines": [line.to_dict() for line in self.lines],
        }
        if self.children:
            payload["children"] = list(self.children)
        return payload

    def pricing_dict(self) -> dict[str, Any]:
        """The `get_po_pricing` view of a PO's locked multi-currency pricing."""
        return {
            "po_id": self.po_id,
            "currency": self.currency,
            "original_total_cost": self.original_total_cost,
            "base_currency": self.base_currency,
            "base_total_cost": self.base_total_cost,
            "fx_rate_ppm": self.fx_rate_ppm,
        }


@dataclass(frozen=True)
class ShortPick:
    """Outcome of shortening one `RESERVED` PO line for a cycle-count loss."""

    order: PurchaseOrder
    shorted_each: int
    refunds: Mapping[str, int]

    @property
    def refunded_credit(self) -> int:
        """Total credit refunded across the shortened line's supplier buckets."""
        return sum(self.refunds.values())


class ReplenishmentService:
    """Store replenishment POs with per-supplier store credit and DC reservations."""

    def __init__(
        self,
        *,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        affinity: AffinityRegistry,
        order_rules: OrderRules,
        clock: BusinessClock,
        credit: CreditRegistry,
        outbox: EventOutbox,
        regions: RegionPolicy,
        lifecycle: SkuLifecycleRegistry,
        pricing: PricingService,
    ) -> None:
        self._master = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._affinity = affinity
        self._order_rules = order_rules
        self._clock = clock
        self._credit = credit
        self._outbox = outbox
        self._regions = regions
        self._lifecycle = lifecycle
        self._pricing = pricing
        self._orders: dict[str, PurchaseOrder] = {}

    def submit_po(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str | None,
        unit_price: int | None,
        lines: Sequence[PoLineRequest],
        allow_split: bool = False,
        allow_cross_region: bool = False,
        allow_substitution: bool = False,
        ttl_days: int | None = None,
    ) -> dict[str, Any]:
        expires_at = expires_at_from_ttl(self._clock, ttl_days)
        substitution_dc = self._substitution_dc(
            dc_id=dc_id,
            allow_substitution=allow_substitution,
            allow_split=allow_split,
        )
        self.require_new_po_id(po_id)
        store = self._master.require_store(store_id)
        currency = store.currency
        fx_rate_ppm = self._pricing.effective_rate(currency, BASE_CURRENCY)
        if dc_id is not None:
            self._master.require_dc(dc_id)
            self._regions.require_dc_permitted(
                store_id=store_id,
                dc_id=dc_id,
                allow_cross_region=allow_cross_region,
            )
        aggregated = self._aggregate_lines(
            lines, currency=currency, explicit_unit_price=unit_price
        )
        for line in aggregated:
            self._order_rules.require_order_multiple(line.sku_id, line.quantity_each)

        if substitution_dc is not None:
            return self._submit_substituted(
                po_id=po_id,
                store_id=store_id,
                dc_id=substitution_dc,
                currency=currency,
                fx_rate_ppm=fx_rate_ppm,
                aggregated=aggregated,
                expires_at=expires_at,
            )
        self._lifecycle.require_orderable([line.sku_id for line in aggregated])

        chosen_dc = dc_id if dc_id is not None else self._select_dc(
            store_id=store_id,
            aggregated=aggregated,
            allow_split=allow_split,
            allow_cross_region=allow_cross_region,
        )
        self._freezes.require_unfrozen(chosen_dc, [line.sku_id for line in aggregated])

        # Every supplier bucket the order touches must have headroom for the full
        # requested cost, checked atomically before any bucket is charged; a split
        # then charges only the immediately reserved portion of each bucket.
        self._credit.require_available_for(
            store_id, base_supplier_charges(aggregated, fx_rate_ppm)
        )

        if allow_split:
            order = self._submit_split(
                po_id=po_id,
                store_id=store_id,
                dc_id=chosen_dc,
                currency=currency,
                fx_rate_ppm=fx_rate_ppm,
                aggregated=aggregated,
                expires_at=expires_at,
            )
        else:
            order = self._reserve_all(
                po_id=po_id,
                store_id=store_id,
                dc_id=chosen_dc,
                currency=currency,
                fx_rate_ppm=fx_rate_ppm,
                lines=aggregated,
                expires_at=expires_at,
            )
        return order.to_dict()

    def require_order(self, po_id: str) -> PurchaseOrder:
        order = self._orders.get(po_id)
        if order is None:
            raise DomainError(
                ERROR_NOT_FOUND, f"Purchase order '{po_id}' does not exist."
            )
        return order

    def require_new_po_id(self, po_id: str) -> None:
        """Reject a PO id already taken by a root PO or one of its split children."""
        for candidate in (po_id, f"{po_id}-A", f"{po_id}-B"):
            if candidate in self._orders:
                raise DomainError(
                    ERROR_CONFLICT, f"Purchase order '{candidate}' already exists."
                )

    def record_reserved_order(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str,
        lines: Sequence[PoLine],
        expires_at: str | None = None,
    ) -> PurchaseOrder:
        """Store an externally reserved PO (e.g. FEFO lot reservation) and charge the store.

        `lines` already carry store-currency per-part unit prices; this method
        resolves the store currency, locks the FX rate, and charges credit in the
        base currency.
        """
        self.require_new_po_id(po_id)
        store = self._master.require_store(store_id)
        currency = store.currency
        fx_rate_ppm = self._pricing.effective_rate(currency, BASE_CURRENCY)
        charges = base_supplier_charges(lines, fx_rate_ppm)
        self._credit.require_available_for(store_id, charges)
        order = PurchaseOrder(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=PO_STATUS_RESERVED,
            total_cost=base_purchase_order_cost(lines, fx_rate_ppm),
            lines=tuple(lines),
            currency=currency,
            original_total_cost=original_purchase_order_cost(lines),
            base_currency=BASE_CURRENCY,
            base_total_cost=base_purchase_order_cost(lines, fx_rate_ppm),
            fx_rate_ppm=fx_rate_ppm,
            expires_at=expires_at,
        )
        self._orders[po_id] = order
        self._credit.charge_for(store_id, charges)
        self._record_reserved(order)
        return order

    def backordered_each(self, dc_id: str, sku_id: str) -> int:
        """Backordered EACH for `sku_id` at `dc_id` across root and child POs."""
        return sum(
            line.quantity_each
            for order in self._orders.values()
            if order.status == PO_STATUS_BACKORDERED and order.dc_id == dc_id
            for line in order.lines
            if line.sku_id == sku_id
        )

    def is_po_id_taken(self, po_id: str) -> bool:
        """Whether any root or child PO already owns `po_id`."""
        return po_id in self._orders

    # --- cancellation / amendment / expiry support ------------------------

    def set_status(self, po_id: str, status: str) -> PurchaseOrder:
        """Overwrite a PO's status (used by cancellation, amendment, and expiry)."""
        order = self.require_order(po_id)
        return self._save(po_id, replace(order, status=status))

    def apply_amendment(
        self, po_id: str, *, lines: Sequence[PoLine], total_cost: int
    ) -> PurchaseOrder:
        """Replace a PO's lines and total cost with its amended (decreased) values."""
        order = self.require_order(po_id)
        return self._save(
            po_id,
            replace(
                order,
                lines=tuple(lines),
                total_cost=total_cost,
                original_total_cost=original_purchase_order_cost(lines),
                base_total_cost=total_cost,
            ),
        )

    def mark_backordered(self, po_id: str) -> PurchaseOrder:
        """Flip a reserved PO to `BACKORDERED` with no charge (used by lot recall)."""
        order = self.require_order(po_id)
        return self._save(
            po_id,
            replace(
                order,
                status=PO_STATUS_BACKORDERED,
                total_cost=0,
                original_total_cost=0,
                base_total_cost=0,
            ),
        )

    def root_of(self, po_id: str) -> PurchaseOrder | None:
        """The split root that owns `po_id` as a child, if any."""
        for order in self._orders.values():
            if po_id in order.children:
                return order
        return None

    def reserved_due(self, as_of: str) -> tuple[tuple[str, str], ...]:
        """`(expires_at, po_id)` for active reservations due on or before `as_of`."""
        return tuple(
            sorted(
                (order.expires_at, order.po_id)
                for order in self._orders.values()
                if order.status == PO_STATUS_RESERVED
                and order.expires_at is not None
                and order.expires_at <= as_of
            )
        )

    # --- PO lifecycle -----------------------------------------------------

    def mark_dispatched(self, po_id: str, *, shipment_id: str) -> PurchaseOrder:
        """`RESERVED` or `STAGED` -> `DISPATCHED`, recording the dispatched shipment id."""
        order = self.require_order(po_id)
        if order.status not in DISPATCHABLE_STATUSES:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is '{order.status}' and cannot be dispatched.",
            )
        return self._save(
            po_id,
            replace(order, status=PO_STATUS_DISPATCHED, shipment_id=shipment_id),
        )

    # --- cross-docking ----------------------------------------------------

    def require_backordered_target(
        self, po_id: str, *, dc_id: str, sku_id: str, quantity_each: int
    ) -> tuple[PurchaseOrder, PoLine]:
        """Validate a cross-dock target: BACKORDERED at `dc_id` with one matching line.

        The matching line must also be able to absorb `quantity_each`.
        """
        order = self._require_status(po_id, PO_STATUS_BACKORDERED)
        if order.dc_id != dc_id:
            raise DomainError(
                ERROR_VALIDATION,
                f"Purchase order '{po_id}' belongs to distribution center "
                f"'{order.dc_id}', not '{dc_id}'.",
            )
        line = _require_single_line(po_id, order, sku_id)
        _require_within_line(po_id, line, quantity_each)
        return order, line

    def mark_staged(self, po_id: str) -> PurchaseOrder:
        """`BACKORDERED` -> `STAGED` once its backorder is fully cross-docked."""
        order = self._require_status(po_id, PO_STATUS_BACKORDERED)
        return self._save(po_id, replace(order, status=PO_STATUS_STAGED))

    def record_staged_child(
        self, *, po_id: str, parent: PurchaseOrder, lines: Sequence[PoLine]
    ) -> PurchaseOrder:
        """Store a STAGED child PO produced by a partial cross-dock of `parent`."""
        if po_id in self._orders:
            raise DomainError(
                ERROR_CONFLICT, f"Purchase order '{po_id}' already exists."
            )
        order = PurchaseOrder(
            po_id=po_id,
            store_id=parent.store_id,
            dc_id=parent.dc_id,
            status=PO_STATUS_STAGED,
            total_cost=base_purchase_order_cost(lines, parent.fx_rate_ppm),
            lines=tuple(lines),
            currency=parent.currency,
            original_total_cost=original_purchase_order_cost(lines),
            base_currency=BASE_CURRENCY,
            base_total_cost=base_purchase_order_cost(lines, parent.fx_rate_ppm),
            fx_rate_ppm=parent.fx_rate_ppm,
        )
        self._orders[po_id] = order
        return order

    def reduce_backordered_line(
        self, po_id: str, *, sku_id: str, parts: Sequence[SupplierPart]
    ) -> PurchaseOrder:
        """Shrink a backordered PO's matching line, keeping the PO `BACKORDERED`.

        `parts` are the still-backordered parts; they must not exceed what the
        line currently holds.
        """
        order = self._require_status(po_id, PO_STATUS_BACKORDERED)
        line = _require_single_line(po_id, order, sku_id)
        remaining = sum(part.quantity_each for part in parts)
        _require_within_line(po_id, line, remaining)
        replacement = PoLine(sku_id=line.sku_id, parts=tuple(parts))
        lines = tuple(
            replacement if candidate is line else candidate
            for candidate in order.lines
        )
        # A backordered PO that was never charged keeps a zero total cost.
        if order.total_cost > 0:
            total_cost = base_purchase_order_cost(lines, order.fx_rate_ppm)
            original_total = original_purchase_order_cost(lines)
            return self._save(
                po_id,
                replace(
                    order,
                    lines=lines,
                    total_cost=total_cost,
                    original_total_cost=original_total,
                    base_total_cost=total_cost,
                ),
            )
        return self._save(
            po_id,
            replace(
                order,
                lines=lines,
                original_total_cost=original_purchase_order_cost(lines),
                base_total_cost=base_purchase_order_cost(lines, order.fx_rate_ppm),
            ),
        )

    # --- cycle-count short picks ------------------------------------------

    def active_reserved_po_ids(self, dc_id: str, sku_id: str) -> tuple[str, ...]:
        """`RESERVED` POs holding `sku_id` at `dc_id`, newest creation first."""
        matching = [
            order.po_id
            for order in self._orders.values()
            if order.status == PO_STATUS_RESERVED
            and order.dc_id == dc_id
            and any(line.sku_id == sku_id for line in order.lines)
        ]
        matching.reverse()
        return tuple(matching)

    def reserved_line_each(self, po_id: str, sku_id: str) -> int:
        """EACH held by `po_id`'s line for `sku_id` (`0` when it has no such line)."""
        order = self.require_order(po_id)
        return sum(line.quantity_each for line in order.lines if line.sku_id == sku_id)

    def short_pick_reserved_line(
        self, po_id: str, *, sku_id: str, shorted_each: int
    ) -> ShortPick:
        """Shrink a `RESERVED` PO's line for `sku_id`, then flip it to `SHORT_PICKED`.

        `shorted_each` is capped at the line's quantity. The released supplier
        parts are refunded per supplier, so each `(store, supplier)` credit bucket
        is reversed by exactly what it was charged, and `total_cost` is rewritten
        from the shortened lines.
        """
        order = self._require_status(po_id, PO_STATUS_RESERVED)
        line = _require_single_line(po_id, order, sku_id)
        shorted = min(line.quantity_each, shorted_each)
        kept, released = take_parts(line.parts, line.quantity_each - shorted)
        lines: list[PoLine] = []
        for candidate in order.lines:
            if candidate is not line:
                lines.append(candidate)
            elif kept:
                lines.append(PoLine(sku_id=line.sku_id, parts=kept))
        updated_lines = tuple(lines)
        updated = self._save(
            po_id,
            replace(
                order,
                status=PO_STATUS_SHORT_PICKED,
                lines=updated_lines,
                total_cost=base_purchase_order_cost(updated_lines, order.fx_rate_ppm),
                original_total_cost=original_purchase_order_cost(updated_lines),
                base_total_cost=base_purchase_order_cost(
                    updated_lines, order.fx_rate_ppm
                ),
            ),
        )
        refunds = MappingProxyType(
            {
                supplier_id: convert_amount(amount, order.fx_rate_ppm)
                for supplier_id, amount in supplier_costs(released).items()
            }
        )
        return ShortPick(order=updated, shorted_each=shorted, refunds=refunds)

    def mark_receipt_pending(self, po_id: str, *, shipment_id: str) -> PurchaseOrder:
        """`RESERVED` -> `RECEIPT_PENDING_DISPATCH`, remembering the receipt shipment."""
        order = self._require_status(po_id, PO_STATUS_RESERVED)
        return self._save(
            po_id,
            replace(
                order,
                status=PO_STATUS_RECEIPT_PENDING_DISPATCH,
                pending_shipment_id=shipment_id,
            ),
        )

    def require_pending_shipment(self, po_id: str, shipment_id: str) -> PurchaseOrder:
        """Return a pending-dispatch PO whose pending receipt matches `shipment_id`."""
        order = self._require_status(po_id, PO_STATUS_RECEIPT_PENDING_DISPATCH)
        if order.pending_shipment_id != shipment_id:
            raise DomainError(
                ERROR_VALIDATION,
                f"Shipment '{shipment_id}' does not match pending receipt shipment "
                f"'{order.pending_shipment_id}' for purchase order '{po_id}'.",
            )
        return order

    def mark_pending_dispatch_delivered(self, po_id: str, *, shipment_id: str) -> PurchaseOrder:
        """`RECEIPT_PENDING_DISPATCH` -> `DELIVERED`, clearing the pending receipt."""
        order = self.require_pending_shipment(po_id, shipment_id)
        return self._save(
            po_id,
            replace(
                order,
                status=PO_STATUS_DELIVERED,
                shipment_id=shipment_id,
                pending_shipment_id=None,
            ),
        )

    def mark_store_receipt_delivered(self, po_id: str) -> PurchaseOrder:
        """`DISPATCHED` -> `DELIVERED` for a normal (in-order) store receipt."""
        order = self._require_status(po_id, PO_STATUS_DISPATCHED)
        return self._save(po_id, replace(order, status=PO_STATUS_DELIVERED))

    def mark_discrepancy_delivered(self, po_id: str, *, has_loss: bool) -> PurchaseOrder:
        """`DISPATCHED` -> `DELIVERED`/`DELIVERED_WITH_DISCREPANCY`."""
        order = self._require_status(po_id, PO_STATUS_DISPATCHED)
        status = (
            PO_STATUS_DELIVERED_WITH_DISCREPANCY if has_loss else PO_STATUS_DELIVERED
        )
        return self._save(po_id, replace(order, status=status))

    def _require_status(self, po_id: str, expected: str) -> PurchaseOrder:
        order = self.require_order(po_id)
        if order.status != expected:
            raise DomainError(
                ERROR_INVALID_STATE,
                f"Purchase order '{po_id}' is '{order.status}', not '{expected}'.",
            )
        return order

    def _save(self, po_id: str, order: PurchaseOrder) -> PurchaseOrder:
        self._orders[po_id] = order
        return order

    def _record_reserved(self, order: PurchaseOrder) -> None:
        """Append the one `PO_RESERVED` outbox event for a freshly reserved PO."""
        self._outbox.append(
            event_type=EVENT_PO_RESERVED,
            entity_id=order.po_id,
            store_id=order.store_id,
            dc_id=order.dc_id,
            sku_id=single_sku_id(order.lines),
            quantity_each=lines_each(order.lines),
            amount=order.total_cost,
        )

    # --- routing ----------------------------------------------------------

    def _select_dc(
        self,
        *,
        store_id: str,
        aggregated: Sequence[PoLine],
        allow_split: bool,
        allow_cross_region: bool,
    ) -> str:
        """Pick the DC to serve this PO from the store's affinity priority list.

        When the store has a region assigned, only DCs of that region stay
        eligible unless cross-region routing was explicitly allowed.
        """
        priority = self._affinity.priority_for(store_id)
        if priority is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"Store '{store_id}' has no DC affinity priority list configured.",
            )
        candidates = self._regions.restrict_dc_ids(
            store_id=store_id,
            dc_ids=priority,
            allow_cross_region=allow_cross_region,
        )
        requested_total = lines_each(aggregated)
        sku_ids = [line.sku_id for line in aggregated]
        best_dc: str | None = None
        best_fulfillable = -1
        for candidate in candidates:
            if self._freezes.first_frozen(candidate, sku_ids) is not None:
                continue
            fulfillable = self._fulfillable_each(candidate, aggregated)
            if not allow_split:
                if fulfillable == requested_total:
                    return candidate
                continue
            # Largest immediately fulfillable total wins; ties keep priority order.
            if fulfillable > best_fulfillable:
                best_dc, best_fulfillable = candidate, fulfillable
        if best_dc is None:
            raise DomainError(
                ERROR_INSUFFICIENT_STOCK,
                f"No eligible distribution center for store '{store_id}'.",
            )
        return best_dc

    def _fulfillable_each(self, dc_id: str, aggregated: Sequence[PoLine]) -> int:
        return sum(self._reservable_each(dc_id, line) for line in aggregated)

    def _reservable_each(self, dc_id: str, line: PoLine) -> int:
        """Immediately reservable EACH for one line at `dc_id`, in whole order multiples."""
        on_hand = self._ledger.balance(dc_available_bucket(dc_id), line.sku_id)
        return reservable_each(
            on_hand_each=on_hand,
            requested_each=line.quantity_each,
            order_multiple_each=self._order_rules.order_multiple_each(line.sku_id),
        )

    # --- substitution-aware ordering --------------------------------------

    def _substitution_dc(
        self, *, dc_id: str | None, allow_substitution: bool, allow_split: bool
    ) -> str | None:
        """The DC a substitution-enabled submission allocates from, if requested.

        Substituting requires an explicit `dc_id` and is mutually exclusive with
        splitting, so unsupported combinations are rejected as `VALIDATION`.
        """
        if not allow_substitution:
            return None
        if dc_id is None:
            raise DomainError(
                ERROR_VALIDATION,
                "'allow_substitution' requires an explicit 'dc_id'.",
            )
        if allow_split:
            raise DomainError(
                ERROR_VALIDATION,
                "'allow_substitution' cannot be combined with 'allow_split'.",
            )
        return dc_id

    def _submit_substituted(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str,
        currency: str,
        fx_rate_ppm: int,
        aggregated: Sequence[PoLine],
        expires_at: str | None,
    ) -> dict[str, Any]:
        """Reserve original stock first, then cover the shortage with substitutes.

        Both credit headroom and stock availability are checked before any
        movement is recorded, so a rejected submission leaves zero state behind.
        """
        lines, substitutions = self._plan_substitutions(
            dc_id=dc_id, aggregated=aggregated
        )
        self._credit.require_available_for(
            store_id, base_supplier_charges(lines, fx_rate_ppm)
        )
        order = self._reserve_all(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            currency=currency,
            fx_rate_ppm=fx_rate_ppm,
            lines=lines,
            expires_at=expires_at,
        )
        return {
            **order.to_dict(),
            "substitutions": [
                substitution.to_dict() for substitution in substitutions
            ],
        }

    def _plan_substitutions(
        self, *, dc_id: str, aggregated: Sequence[PoLine]
    ) -> tuple[list[PoLine], list[Substitution]]:
        """Plan the actually reserved lines of a substitution-enabled PO.

        Each requested line reserves as much of its own SKU as `dc_id` holds in
        whole order multiples, then covers its remaining original-equivalent
        shortage from its substitutes in priority order. Substitute stock already
        promised to an earlier line of the same PO is not promised twice.
        """
        planned_lines: list[PoLine] = []
        substitutions: list[Substitution] = []
        remaining_by_sku: dict[str, int] = {}
        for line in aggregated:
            direct_each = self._direct_each(dc_id, line)
            direct_parts, _ = take_parts(line.parts, direct_each)
            if direct_parts:
                planned_lines.append(PoLine(sku_id=line.sku_id, parts=direct_parts))
            shortage = line.quantity_each - direct_each
            for substitute in self._lifecycle.substitutes_for(line.sku_id):
                if shortage <= 0:
                    break
                covered = self._cover_with_substitute(
                    dc_id=dc_id,
                    original_sku_id=line.sku_id,
                    original_unit_price=line.parts[0].unit_price,
                    substitute=substitute,
                    shortage_equiv=shortage,
                    remaining_by_sku=remaining_by_sku,
                )
                if covered is None:
                    continue
                substitute_line, substitution = covered
                planned_lines.append(substitute_line)
                substitutions.append(substitution)
                shortage -= substitution.original_equiv_each
            if shortage > 0:
                raise DomainError(
                    ERROR_INSUFFICIENT_STOCK,
                    f"SKU '{line.sku_id}' at distribution center '{dc_id}' is short "
                    f"{shortage} each and no configured substitute can cover it.",
                )
        return planned_lines, substitutions

    def _direct_each(self, dc_id: str, line: PoLine) -> int:
        """Original-SKU EACH one line reserves directly at `dc_id`.

        A discontinued or frozen original SKU contributes nothing, which sends
        its whole quantity to the substitute list.
        """
        if self._lifecycle.is_discontinued(line.sku_id) or self._freezes.is_frozen(
            dc_id, line.sku_id
        ):
            return 0
        return self._reservable_each(dc_id, line)

    def _cover_with_substitute(
        self,
        *,
        dc_id: str,
        original_sku_id: str,
        original_unit_price: int,
        substitute: Substitute,
        shortage_equiv: int,
        remaining_by_sku: dict[str, int],
    ) -> tuple[PoLine, Substitution] | None:
        """Cover as much original-equivalent shortage as one substitute can.

        The substitute reserves `take_equiv * ratio` EACH and is billed at the
        original unit price for `take_equiv` original-equivalent EACH against the
        substitute SKU's own supplier bucket.
        """
        if self._lifecycle.is_discontinued(
            substitute.sku_id
        ) or self._freezes.is_frozen(dc_id, substitute.sku_id):
            return None
        available_each = remaining_by_sku.get(substitute.sku_id)
        if available_each is None:
            available_each = max(
                0,
                self._ledger.balance(
                    dc_available_bucket(dc_id), substitute.sku_id
                ),
            )
        take_equiv = substitute_take_equiv(
            shortage_equiv=shortage_equiv,
            ratio=substitute.ratio,
            available_each=available_each,
            order_multiple_each=self._order_rules.order_multiple_each(
                substitute.sku_id
            ),
        )
        take_each = take_equiv * substitute.ratio
        remaining_by_sku[substitute.sku_id] = available_each - take_each
        if take_equiv <= 0:
            return None
        supplier_id = self._master.line_supplier_id(substitute.sku_id, None)
        return (
            PoLine(
                sku_id=substitute.sku_id,
                parts=(SupplierPart(supplier_id, take_each, original_unit_price),),
                charge_each=take_equiv,
            ),
            Substitution(
                original_sku_id=original_sku_id,
                substitute_sku_id=substitute.sku_id,
                original_equiv_each=take_equiv,
                substitute_each=take_each,
            ),
        )

    # --- order creation ---------------------------------------------------

    def _reserve_all(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str,
        currency: str,
        fx_rate_ppm: int,
        lines: Sequence[PoLine],
        expires_at: str | None = None,
    ) -> PurchaseOrder:
        """Reserve every line at `dc_id`, charge the store, and store a RESERVED PO."""
        total_cost = base_purchase_order_cost(lines, fx_rate_ppm)
        # record_many validates every line (including availability) before applying
        # anything, so a rejected PO leaves zero ledger, credit, or PO state behind.
        self._ledger.record_many(
            [
                MovementRequest(
                    movement_id=f"PO:{po_id}:{index}",
                    from_bucket=dc_available_bucket(dc_id),
                    to_bucket=dc_reserved_bucket(dc_id),
                    sku_id=line.sku_id,
                    quantity_each=line.quantity_each,
                    cause_id=po_id,
                )
                for index, line in enumerate(lines)
            ]
        )
        self._credit.charge_for(store_id, base_supplier_charges(lines, fx_rate_ppm))
        order = PurchaseOrder(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=PO_STATUS_RESERVED,
            total_cost=total_cost,
            lines=tuple(lines),
            currency=currency,
            original_total_cost=original_purchase_order_cost(lines),
            base_currency=BASE_CURRENCY,
            base_total_cost=total_cost,
            fx_rate_ppm=fx_rate_ppm,
            expires_at=expires_at,
        )
        self._orders[po_id] = order
        self._record_reserved(order)
        return order

    def _submit_split(
        self,
        *,
        po_id: str,
        store_id: str,
        dc_id: str,
        currency: str,
        fx_rate_ppm: int,
        aggregated: Sequence[PoLine],
        expires_at: str | None = None,
    ) -> PurchaseOrder:
        """Serve what is on hand now and backorder the shortfall."""
        immediate, backordered = self._split_lines(dc_id, aggregated)
        if not immediate:
            order = PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=PO_STATUS_BACKORDERED,
                total_cost=0,
                lines=tuple(aggregated),
                currency=currency,
                original_total_cost=original_purchase_order_cost(aggregated),
                base_currency=BASE_CURRENCY,
                base_total_cost=base_purchase_order_cost(aggregated, fx_rate_ppm),
                fx_rate_ppm=fx_rate_ppm,
            )
            self._orders[po_id] = order
            return order
        if not backordered:
            return self._reserve_all(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                currency=currency,
                fx_rate_ppm=fx_rate_ppm,
                lines=aggregated,
                expires_at=expires_at,
            )

        immediate_id = f"{po_id}-A"
        backorder_id = f"{po_id}-B"
        immediate_order = self._reserve_all(
            po_id=immediate_id,
            store_id=store_id,
            dc_id=dc_id,
            currency=currency,
            fx_rate_ppm=fx_rate_ppm,
            lines=immediate,
            expires_at=expires_at,
        )
        backorder_order = PurchaseOrder(
            po_id=backorder_id,
            store_id=store_id,
            dc_id=dc_id,
            status=PO_STATUS_BACKORDERED,
            total_cost=base_purchase_order_cost(backordered, fx_rate_ppm),
            lines=tuple(backordered),
            currency=currency,
            original_total_cost=original_purchase_order_cost(backordered),
            base_currency=BASE_CURRENCY,
            base_total_cost=base_purchase_order_cost(backordered, fx_rate_ppm),
            fx_rate_ppm=fx_rate_ppm,
        )
        self._orders[backorder_id] = backorder_order
        root = PurchaseOrder(
            po_id=po_id,
            store_id=store_id,
            dc_id=dc_id,
            status=PO_STATUS_SPLIT,
            total_cost=immediate_order.total_cost,
            lines=tuple(aggregated),
            currency=currency,
            original_total_cost=original_purchase_order_cost(aggregated),
            base_currency=BASE_CURRENCY,
            base_total_cost=base_purchase_order_cost(aggregated, fx_rate_ppm),
            fx_rate_ppm=fx_rate_ppm,
            children=(immediate_id, backorder_id),
        )
        self._orders[po_id] = root
        return root

    def _split_lines(
        self, dc_id: str, aggregated: Sequence[PoLine]
    ) -> tuple[list[PoLine], list[PoLine]]:
        """Partition aggregated lines into immediately reservable and backordered.

        Each line's per-supplier parts are split in order, so the immediate and
        backordered children together account for exactly the parent's parts.
        """
        immediate: list[PoLine] = []
        backordered: list[PoLine] = []
        for line in aggregated:
            reservable = self._reservable_each(dc_id, line)
            taken, rest = take_parts(line.parts, reservable)
            if taken:
                immediate.append(PoLine(sku_id=line.sku_id, parts=taken))
            if rest:
                backordered.append(PoLine(sku_id=line.sku_id, parts=rest))
        return immediate, backordered

    def _aggregate_lines(
        self,
        lines: Sequence[PoLineRequest],
        *,
        currency: str,
        explicit_unit_price: int | None,
    ) -> list[PoLine]:
        """Convert every line to EACH, price each part, and merge repeats per SKU.

        First-seen SKU order is preserved. Each merged line keeps the per-supplier
        breakdown of the requested lines, so each part's cost lands in exactly one
        `(store, supplier)` credit bucket at its own store-currency unit price.
        """
        parts_by_sku: dict[str, dict[str, tuple[int, int]]] = {}
        for line in lines:
            quantity_each = self._master.to_each(
                line.sku_id, line.quantity, line.unit, supplier_id=line.supplier_id
            )
            supplier_id = self._master.line_supplier_id(line.sku_id, line.supplier_id)
            unit_price = self._resolve_unit_price(
                line.sku_id, supplier_id, currency, explicit_unit_price
            )
            supplier_parts = parts_by_sku.setdefault(line.sku_id, {})
            quantity, _ = supplier_parts.get(supplier_id, (0, unit_price))
            supplier_parts[supplier_id] = (quantity + quantity_each, unit_price)
        return [
            PoLine(
                sku_id=sku_id,
                parts=tuple(
                    SupplierPart(supplier_id, quantity, unit_price)
                    for supplier_id, (quantity, unit_price) in supplier_parts.items()
                ),
            )
            for sku_id, supplier_parts in parts_by_sku.items()
        ]

    def _resolve_unit_price(
        self,
        sku_id: str,
        supplier_id: str,
        currency: str,
        explicit_unit_price: int | None,
    ) -> int:
        """Explicit `unit_price` wins; otherwise the registered price list, else NOT_FOUND."""
        if explicit_unit_price is not None:
            return explicit_unit_price
        price = self._pricing.price_for(sku_id, supplier_id, currency)
        if price is None:
            raise DomainError(
                ERROR_NOT_FOUND,
                f"No price list entry for SKU '{sku_id}', supplier '{supplier_id}', "
                f"and currency '{currency}'.",
            )
        return price


def lines_each(lines: Sequence[PoLine]) -> int:
    """Total EACH across `lines` (the single PO/line quantity rule)."""
    return sum(line.quantity_each for line in lines)


def line_charge_each(line: PoLine) -> int:
    """Charge basis of one line: its original-equivalent EACH, else its quantity."""
    return line.quantity_each if line.charge_each is None else line.charge_each


def lines_charge_each(lines: Sequence[PoLine]) -> int:
    """Total charged EACH across `lines` (substitute lines bill their equivalence)."""
    return sum(line_charge_each(line) for line in lines)


def single_sku_id(lines: Sequence[PoLine]) -> str | None:
    """The SKU of a single-line PO, or `None` when the PO spans multiple SKUs."""
    return lines[0].sku_id if len(lines) == 1 else None


def take_parts(
    parts: Sequence[SupplierPart],
    quantity_each: int,
    *,
    preferred_supplier_id: str | None = None,
) -> tuple[tuple[SupplierPart, ...], tuple[SupplierPart, ...]]:
    """Split `parts` into the first `quantity_each` units and the remainder.

    Each resulting part keeps its original store-currency `unit_price`. With
    `preferred_supplier_id`, that supplier's parts are consumed first, so a
    supplier-specific reservation or cross-dock charges the matching bucket.
    """
    ordered = tuple(parts)
    if preferred_supplier_id is not None:
        ordered = tuple(
            part for part in ordered if part.supplier_id == preferred_supplier_id
        ) + tuple(part for part in ordered if part.supplier_id != preferred_supplier_id)
    taken: list[SupplierPart] = []
    rest: list[SupplierPart] = []
    remaining = quantity_each
    for part in ordered:
        if remaining <= 0:
            rest.append(part)
        elif part.quantity_each <= remaining:
            taken.append(part)
            remaining -= part.quantity_each
        else:
            taken.append(
                SupplierPart(part.supplier_id, remaining, part.unit_price)
            )
            rest.append(
                SupplierPart(
                    part.supplier_id, part.quantity_each - remaining, part.unit_price
                )
            )
            remaining = 0
    return tuple(taken), tuple(rest)


def supplier_costs(parts: Sequence[SupplierPart]) -> dict[str, int]:
    """Store-currency cost of `parts` grouped per supplier id."""
    costs: dict[str, int] = {}
    for part in parts:
        costs[part.supplier_id] = (
            costs.get(part.supplier_id, 0) + part.quantity_each * part.unit_price
        )
    return costs


def line_costs(line: PoLine) -> dict[str, int]:
    """Single per-line per-supplier store-currency cost rule.

    A line without a `charge_each` bills its parts at their own `unit_price`; a
    substitute line bills its original-equivalent `charge_each` at the original
    unit price carried by its (single) supplier part.
    """
    if line.charge_each is None:
        return supplier_costs(line.parts)
    total = line.charge_each * line.parts[0].unit_price
    charged_each = line.quantity_each
    costs: dict[str, int] = {}
    for part in line.parts:
        share = 0 if charged_each <= 0 else (total * part.quantity_each) // charged_each
        costs[part.supplier_id] = costs.get(part.supplier_id, 0) + share
    return costs


def supplier_charges(lines: Sequence[PoLine]) -> dict[str, int]:
    """Single per-supplier store-currency cost rule, grouped by `supplier_id`."""
    charges: dict[str, int] = {}
    for line in lines:
        for supplier_id, amount in line_costs(line).items():
            charges[supplier_id] = charges.get(supplier_id, 0) + amount
    return charges


def original_purchase_order_cost(lines: Sequence[PoLine]) -> int:
    """Total store-currency cost of `lines`."""
    return sum(supplier_charges(lines).values())


def base_supplier_charges(
    lines: Sequence[PoLine], fx_rate_ppm: int
) -> dict[str, int]:
    """Per-supplier base-currency (USD) charges for `lines` at a locked FX rate."""
    return {
        supplier_id: convert_amount(amount, fx_rate_ppm)
        for supplier_id, amount in supplier_charges(lines).items()
    }


def base_purchase_order_cost(lines: Sequence[PoLine], fx_rate_ppm: int) -> int:
    """Total base-currency (USD) cost of `lines` at a locked FX rate."""
    return sum(base_supplier_charges(lines, fx_rate_ppm).values())


def _require_single_line(po_id: str, order: PurchaseOrder, sku_id: str) -> PoLine:
    """Return the PO's one line for `sku_id`; reject zero or ambiguous matches."""
    matching = [line for line in order.lines if line.sku_id == sku_id]
    if len(matching) != 1:
        raise DomainError(
            ERROR_VALIDATION,
            f"Purchase order '{po_id}' has {len(matching)} lines for SKU "
            f"'{sku_id}', expected exactly 1.",
        )
    return matching[0]


def _require_within_line(po_id: str, line: PoLine, quantity_each: int) -> None:
    """Reject cross-docking more EACH than a backordered line still needs."""
    if quantity_each > line.quantity_each:
        raise DomainError(
            ERROR_VALIDATION,
            f"Staging {quantity_each} each exceeds the {line.quantity_each} each still "
            f"backordered for SKU '{line.sku_id}' on purchase order '{po_id}'.",
        )


def reservable_each(*, on_hand_each: int, requested_each: int, order_multiple_each: int) -> int:
    """Single rule for how much of a requested line is immediately reservable.

    The immediately reservable quantity is capped by on-hand and requested stock,
    then floored to a whole multiple of the SKU's order multiple.
    """
    available = min(max(0, on_hand_each), requested_each)
    return (available // order_multiple_each) * order_multiple_each


# --- operation handlers ---------------------------------------------------


def parse_lines(request: Request) -> list[PoLineRequest]:
    """Parse a request's `lines` array into validated replenishment line requests."""
    raw_lines = require_list(request.get("lines"), "lines")
    if not raw_lines:
        raise DomainError(ERROR_VALIDATION, "'lines' must not be empty.")
    lines: list[PoLineRequest] = []
    for index, raw_line in enumerate(raw_lines):
        line = require_mapping(raw_line, f"lines[{index}]")
        lines.append(
            PoLineRequest(
                sku_id=require_text(line.get("sku_id"), f"lines[{index}].sku_id"),
                quantity=require_positive_int(line.get("quantity"), f"lines[{index}].quantity"),
                unit=require_unit(line.get("unit"), f"lines[{index}].unit"),
                supplier_id=optional_text(line, "supplier_id"),
            )
        )
    return lines


def submit_po_from_request(
    service: ReplenishmentService, request: Request, *, allow_split: bool
) -> dict[str, Any]:
    """Parse the shared store-PO fields and submit with the caller's split rule.

    Used by `submit_po` (request's `allow_split`) and by `place_order` (the
    resolved allocation policy), so both share one parse/validation path.
    """
    return service.submit_po(
        po_id=require_text(request.get("po_id"), "po_id"),
        store_id=require_text(request.get("store_id"), "store_id"),
        dc_id=optional_text(request, "dc_id"),
        unit_price=optional_non_negative_int(request, "unit_price"),
        lines=parse_lines(request),
        allow_split=allow_split,
        allow_cross_region=allow_cross_region(request),
        allow_substitution=optional_bool(request, "allow_substitution", default=False),
        ttl_days=optional_positive_int(request, "ttl_days"),
    )


def _submit_po(service: ReplenishmentService, request: Request) -> dict[str, Any]:
    return submit_po_from_request(
        service,
        request,
        allow_split=optional_bool(request, "allow_split", default=False),
    )


def _get_po(service: ReplenishmentService, request: Request) -> dict[str, Any]:
    return service.require_order(require_text(request.get("po_id"), "po_id")).to_dict()


def _get_po_pricing(service: ReplenishmentService, request: Request) -> dict[str, Any]:
    return service.require_order(
        require_text(request.get("po_id"), "po_id")
    ).pricing_dict()


def handlers(service: ReplenishmentService) -> dict[str, Handler]:
    return {
        "submit_po": lambda request: _submit_po(service, request),
        "get_po": lambda request: _get_po(service, request),
        "get_po_pricing": lambda request: _get_po_pricing(service, request),
    }
