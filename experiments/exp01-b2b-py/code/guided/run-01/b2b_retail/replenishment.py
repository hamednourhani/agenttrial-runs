"""Store replenishment POs: cumulative credit checks, atomic DC reservation, splitting."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Sequence

from b2b_retail.affinity import AffinityService
from b2b_retail.clock import BusinessClock
from b2b_retail.credit import CreditBook, CreditCharge
from b2b_retail.currency import BASE_CURRENCY, CurrencyService, PoMoney, convert_to_base
from b2b_retail.errors import (
    duplicate_id,
    invalid_request,
    location_frozen,
    no_eligible_dc,
    not_found,
)
from b2b_retail.ledger import MovementStamp, StockLedger, dc_available_bucket
from b2b_retail.lifecycle import (
    LifecycleService,
    ReservationDemand,
    SubstitutionEntry,
)
from b2b_retail.master_data import Dc, MasterData, Sku, Store
from b2b_retail.order_rules import (
    OrderRulesService,
    floor_to_multiple,
    require_exact_multiple,
)
from b2b_retail.outbox import EVENT_PO_RESERVED, EventOutbox, single_sku_id
from b2b_retail.reconciliation import FreezeRegistry
from b2b_retail.regions import (
    StoreRegionBook,
    region_conflicts,
    require_store_region_access,
)
from b2b_retail.uom import convert_to_each
from b2b_retail.vendor_packs import VendorPackService

PO_STATUS_RESERVED = "RESERVED"
PO_STATUS_DISPATCHED = "DISPATCHED"
PO_STATUS_RECEIPT_PENDING_DISPATCH = "RECEIPT_PENDING_DISPATCH"
PO_STATUS_DELIVERED = "DELIVERED"
PO_STATUS_DELIVERED_WITH_DISCREPANCY = "DELIVERED_WITH_DISCREPANCY"
PO_STATUS_BACKORDERED = "BACKORDERED"
PO_STATUS_SPLIT = "SPLIT"
PO_STATUS_STAGED = "STAGED"
PO_STATUS_CANCELLED = "CANCELLED"
PO_STATUS_PARTIALLY_CANCELLED = "PARTIALLY_CANCELLED"
PO_STATUS_EXPIRED = "EXPIRED"
PO_STATUS_SHORT_PICKED = "SHORT_PICKED"

# A split root `PO-1` owns exactly two children: `PO-1-A` (reserved, immediate) and
# `PO-1-B` (backordered).
SPLIT_IMMEDIATE_SUFFIX = "-A"
SPLIT_BACKORDER_SUFFIX = "-B"


@dataclass(frozen=True)
class RequestedLine:
    """One validated request line, still expressed in the caller's unit."""

    sku_id: str
    quantity: int
    unit: str
    supplier_id: str | None = None


@dataclass(frozen=True)
class PoDraft:
    """A shape-validated `submit_po` request, before any business rule is applied.

    `unit_price` is optional: when omitted, every line is priced from the price
    list entry of its `(sku_id, supplier_id)` in the store's currency.
    """

    po_id: str
    store_id: str
    dc_id: str | None
    unit_price: int | None
    lines: tuple[RequestedLine, ...]
    allow_split: bool = False
    ttl_days: int | None = None
    allow_cross_region: bool = False
    allow_substitution: bool = False


@dataclass(frozen=True)
class PoLine:
    """One PO line: EACH units, the supplier that owns them and their price.

    `supplier_id` is the line's own supplier when the request named one, else
    the SKU's registered supplier. It decides which `(store, supplier)` credit
    bucket the line's cost is charged to. Lines are summed per
    `(sku_id, supplier_id)` so one PO can carry the same SKU from two suppliers
    without mixing their credit buckets, while `serialized_lines` merges them
    back per SKU so every serialized line shape stays unchanged.

    `unit_price` is the line's per-EACH price in the PO's own currency, resolved
    when the PO was raised (the request's explicit price, else the price list
    entry for the line's `(sku_id, supplier_id)`). It is kept on the record and
    out of the serialized shape, like every other pricing fact.
    """

    sku_id: str
    quantity_each: int
    supplier_id: str
    unit_price: int = 0


@dataclass(frozen=True)
class PurchaseOrder:
    """An immutable stored purchase order.

    Every price lives on the PO's lines (`PoLine.unit_price`, in the PO's own
    currency) and every money figure here is in the base currency, converted at
    the PO's locked rate; the per-line prices stay out of `to_dict`, whose shape
    is the serialized contract.

    `expires_at` is the date a `RESERVED` PO expires on, resolved from the
    requested `ttl_days` and the business clock; `None` means it never expires.
    It is kept on the record (and out of `to_dict`, whose shape stays
    unchanged), because expiry is an internal lifecycle fact, not part of the
    PO's serialized contract.

    `credit_charges` is the exact per-supplier credit this PO has charged (and
    therefore the exact buckets a cancellation, expiry or amendment refunds).
    It is kept on the record and out of `to_dict` for the same reason.

    `substitutions` records the substitutions a substitute-aware submission
    made: `None` when the request never asked for substitution (so the
    serialized shape stays unchanged), an empty tuple when it asked and every
    line was filled directly.

    `money` and `original_total_cost` are the PO's FX lock: the currency it was
    priced in and the rate that converted it into base USD. `total_cost` is
    always the base-currency figure ("the system base currency for credit,
    refunds and settlement"), so a later FX move can never rewrite it, and
    `original_total_cost` keeps the amount in the PO's own currency.
    """

    po_id: str
    store_id: str
    dc_id: str
    status: str
    total_cost: int
    lines: tuple[PoLine, ...]
    children: tuple[str, ...] = ()
    expires_at: str | None = None
    credit_charges: tuple[CreditCharge, ...] = ()
    substitutions: tuple[SubstitutionEntry, ...] | None = None
    money: PoMoney = PoMoney()
    original_total_cost: int = 0

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "po_id": self.po_id,
            "store_id": self.store_id,
            "dc_id": self.dc_id,
            "status": self.status,
            "total_cost": self.total_cost,
            "lines": serialized_lines(self.lines),
        }
        if self.children:
            # Only a split root owns children; leaving the key out otherwise keeps
            # every non-split PO's shape unchanged.
            payload["children"] = list(self.children)
        if self.substitutions is not None:
            # Only a substitute-aware submission reports substitutions, so every
            # other PO's serialized shape stays unchanged.
            payload["substitutions"] = [
                substitution.to_dict() for substitution in self.substitutions
            ]
        return payload

    def pricing_dict(self) -> dict[str, Any]:
        """Report the PO's FX-locked pricing; the `get_po_pricing` shape."""
        return {
            "po_id": self.po_id,
            "currency": self.money.currency,
            "original_total_cost": self.original_total_cost,
            "base_currency": BASE_CURRENCY,
            "base_total_cost": self.total_cost,
            "fx_rate_ppm": self.money.fx_rate_ppm,
        }


class PurchaseOrderBook:
    """Owns stored purchase orders; one instance per system."""

    def __init__(self) -> None:
        self._orders: dict[str, PurchaseOrder] = {}

    def exists(self, po_id: str) -> bool:
        return po_id in self._orders

    def add(self, order: PurchaseOrder) -> PurchaseOrder:
        if order.po_id in self._orders:
            raise duplicate_id("po", order.po_id)
        self._orders[order.po_id] = order
        return order

    def replace(self, order: PurchaseOrder) -> PurchaseOrder:
        """Store the next state of an existing purchase order."""
        if order.po_id not in self._orders:
            raise not_found("po", order.po_id)
        self._orders[order.po_id] = order
        return order

    def require(self, po_id: str) -> PurchaseOrder:
        order = self._orders.get(po_id)
        if order is None:
            raise not_found("po", po_id)
        return order

    def count(self) -> int:
        """Return how many PO records are stored, split roots and children alike."""
        return len(self._orders)

    def all_orders(self) -> tuple[PurchaseOrder, ...]:
        """Return every stored PO, split roots and their children alike.

        POs are reported in creation order; callers that need another order
        (the `query_pos` sort keys) order the snapshot themselves.
        """
        return tuple(self._orders.values())

    def orders_at(self, dc_id: str) -> tuple[PurchaseOrder, ...]:
        """Return every PO held at `dc_id`, split roots and their children alike."""
        return tuple(
            order for order in self._orders.values() if order.dc_id == dc_id
        )

    def backordered_each(self, dc_id: str, sku_id: str) -> int:
        """Sum the backordered EACH of every PO at the DC, roots and children alike.

        Only a `BACKORDERED` PO still owes a store stock it could not reserve, so
        only its lines are demand a DC has already promised away.
        """
        return sum(
            line.quantity_each
            for order in self.orders_at(dc_id)
            if order.status == PO_STATUS_BACKORDERED
            for line in order.lines
            if line.sku_id == sku_id
        )

    def parent_of(self, child_po_id: str) -> PurchaseOrder | None:
        """Return the split root owning `child_po_id`, or None when it has no parent."""
        for order in self._orders.values():
            if child_po_id in order.children:
                return order
        return None

    def reserved_with_sku_newest_first(
        self, dc_id: str, sku_id: str
    ) -> tuple[PurchaseOrder, ...]:
        """Return the `RESERVED` POs at `dc_id` carrying `sku_id`, newest first.

        Reverse creation order is the order a cycle count shortfall consumes
        reservations in: the most recent promise is the one shortened first.
        Only a `RESERVED` PO holds stock in `DC:<dc>:RESERVED`, so a dispatched,
        staged, delivered or otherwise parked PO is never a candidate.
        """
        return tuple(
            order
            for order in reversed(self._orders.values())
            if order.status == PO_STATUS_RESERVED
            and order.dc_id == dc_id
            and line_quantity_each(order.lines, sku_id) > 0
        )

    def reserved_orders(self) -> tuple[PurchaseOrder, ...]:
        """Return every `RESERVED` PO, in creation order.

        Only a `RESERVED` PO holds stock in `DC:<dc>:RESERVED` against a FEFO
        lot allocation, so this is the candidate set a recall re-picks from.
        """
        return tuple(
            order
            for order in self._orders.values()
            if order.status == PO_STATUS_RESERVED
        )

    def due_for_expiry(self, as_of_date: str) -> tuple[tuple[str, str], ...]:
        """List `(expires_at, po_id)` of every active reservation already due.

        Only a `RESERVED` PO holds stock against credit, so only a `RESERVED` PO
        can expire: a dispatched, delivered, cancelled or already expired PO is
        never returned, however old its `expires_at` is.
        """
        due: list[tuple[str, str]] = []
        for order in self._orders.values():
            expires_at = order.expires_at
            if order.status != PO_STATUS_RESERVED or expires_at is None:
                continue
            if expires_at <= as_of_date:
                due.append((expires_at, order.po_id))
        return tuple(sorted(due))


class ReplenishmentService:
    """Submits replenishment POs against store credit and one DC's stock.

    The DC is either named explicitly in the request or picked from the store's
    affinity list: the first DC that can serve the whole PO, or — when the PO
    allows splitting — the non-frozen DC that can serve the most EACH now.
    """

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        credit: CreditBook,
        orders: PurchaseOrderBook,
        freezes: FreezeRegistry,
        affinity: AffinityService,
        vendor_packs: VendorPackService,
        order_rules: OrderRulesService,
        clock: BusinessClock,
        outbox: EventOutbox,
        regions: StoreRegionBook,
        lifecycle: LifecycleService,
        currency: CurrencyService,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._credit = credit
        self._orders = orders
        self._freezes = freezes
        self._affinity = affinity
        self._vendor_packs = vendor_packs
        self._order_rules = order_rules
        self._clock = clock
        self._outbox = outbox
        self._regions = regions
        self._lifecycle = lifecycle
        self._currency = currency

    def submit(self, draft: PoDraft, *, stamp: MovementStamp) -> PurchaseOrder:
        """Validate every rule, then reserve stock, charge credit and store the PO."""
        self._require_free_po_id(draft.po_id)
        # An optional TTL is resolved before any state changes, so an unset
        # clock rejects the whole PO untouched.
        expires_at = self._clock.expires_at(draft.ttl_days)
        store = self._master_data.require_store(draft.store_id)
        explicit_dc = (
            self._master_data.require_dc(draft.dc_id)
            if draft.dc_id is not None
            else None
        )
        self._require_regional_access(store.store_id, explicit_dc, draft)
        lines = self._aggregate_lines(draft.lines)
        self._require_order_multiples(lines)
        # Pricing and the FX lock are resolved before any branch runs, so a
        # missing price list entry or FX rate rejects the PO atomically.
        money = self._money_for(store, stamp)
        priced = self._priced_lines(lines, draft, money)
        if draft.allow_substitution:
            return self._submit_with_substitution(
                draft, store, explicit_dc, priced, money, expires_at, stamp
            )
        self._require_active_skus(priced)
        if draft.allow_split:
            return self._submit_split(
                draft, store, explicit_dc, priced, money, expires_at, stamp
            )
        return self._submit_all_or_nothing(
            draft, store, explicit_dc, priced, money, expires_at, stamp
        )

    def get(self, po_id: str) -> PurchaseOrder:
        """Return the stored PO for `po_id`, or fail when it does not exist."""
        return self._orders.require(po_id)

    # -- pricing ------------------------------------------------------------
    def _money_for(self, store: Store, stamp: MovementStamp) -> PoMoney:
        """Lock this order's currency and FX rate, dated by the request stamp."""
        return self._currency.money_for(store.store_id, stamp.occurred_at)

    def _priced_lines(
        self,
        lines: Sequence[PoLine],
        draft: PoDraft,
        money: PoMoney,
    ) -> tuple[PoLine, ...]:
        """Give every line its unit price in the store's currency.

        An explicit request `unit_price` wins for the whole PO; otherwise each
        line is priced from its own `(sku_id, supplier_id)` price list entry,
        and any missing entry rejects the order before it is priced.
        """
        prices = self._currency.unit_prices(
            ((line.sku_id, line.supplier_id) for line in lines),
            currency=money.currency,
            explicit_unit_price=draft.unit_price,
        )
        return tuple(
            replace(line, unit_price=prices[(line.sku_id, line.supplier_id)])
            for line in lines
        )

    # -- all-or-nothing submission -----------------------------------------
    def _submit_all_or_nothing(
        self,
        draft: PoDraft,
        store: Store,
        explicit_dc: Dc | None,
        lines: tuple[PoLine, ...],
        money: PoMoney,
        expires_at: str | None,
        stamp: MovementStamp,
    ) -> PurchaseOrder:
        """Reserve the whole PO at one DC or reject it entirely."""
        dc = self._resolve_dc(
            draft.store_id, explicit_dc, lines, draft.allow_cross_region
        )
        # All checks happen before any state changes, so a rejection is atomic.
        self._credit.require_charges(store, charges_of(lines, money))
        return self._reserve_and_store(
            draft.po_id,
            store.store_id,
            dc.dc_id,
            lines,
            lines_original_cost(lines),
            money,
            expires_at=expires_at,
            stamp=stamp,
        )

    # -- substitute-aware submission ---------------------------------------
    def _submit_with_substitution(
        self,
        draft: PoDraft,
        store: Store,
        explicit_dc: Dc | None,
        lines: tuple[PoLine, ...],
        money: PoMoney,
        expires_at: str | None,
        stamp: MovementStamp,
    ) -> PurchaseOrder:
        """Reserve the PO at one DC, filling any shortage from substitutes.

        The requested SKU's own tradable stock is taken first, then its
        configured substitutes in priority order; every piece is priced at the
        requested line's unit price for the original-equivalent EACH it covers,
        and each substitute charges its own supplier's credit bucket. Planning,
        credit and availability are all decided before anything is written, so
        a rejection leaves the ledger, credit and PO book untouched.
        """
        if explicit_dc is None:
            raise invalid_request("allow_substitution requires an explicit dc_id.")
        plan = self._lifecycle.plan_substitution(
            explicit_dc.dc_id,
            tuple(
                ReservationDemand(
                    sku_id=line.sku_id,
                    quantity_each=line.quantity_each,
                    supplier_id=line.supplier_id,
                )
                for line in lines
            ),
            {
                (line.sku_id, line.supplier_id): line.unit_price
                for line in lines
            },
        )
        charges = base_charges(plan.charges, money.fx_rate_ppm)
        self._credit.require_charges(store, charges)
        reserved = tuple(
            PoLine(
                sku_id=piece.sku_id,
                quantity_each=piece.quantity_each,
                supplier_id=piece.supplier_id,
                unit_price=piece.unit_price,
            )
            for piece in plan.pieces
        )
        return self._reserve_and_store(
            draft.po_id,
            store.store_id,
            explicit_dc.dc_id,
            reserved,
            plan.total_cost,
            money,
            expires_at=expires_at,
            stamp=stamp,
            charges=charges,
            substitutions=plan.substitutions,
        )

    # -- split-aware submission --------------------------------------------
    def _submit_split(
        self,
        draft: PoDraft,
        store: Store,
        explicit_dc: Dc | None,
        lines: tuple[PoLine, ...],
        money: PoMoney,
        expires_at: str | None,
        stamp: MovementStamp,
    ) -> PurchaseOrder:
        """Reserve what is available now and backorder the shortfall.

        Wholly available orders, wholly unavailable orders and partially
        available orders (which split into `-A`/`-B` children) are all decided
        here; every check runs before any state changes. A TTL only ever applies
        to the `RESERVED` child, since only reserved stock is on the clock.
        """
        dc = self._resolve_split_dc(
            draft.store_id, explicit_dc, lines, draft.allow_cross_region
        )
        immediate, backordered = self._partition(dc.dc_id, lines)
        immediate_cost = lines_original_cost(immediate)
        # Credit is checked against the whole order's per-supplier cost, but only
        # the immediately reserved EACH are ever charged.
        self._credit.require_charges(store, charges_of(lines, money))
        if not immediate:
            return self._store_backorder(
                draft.po_id, store.store_id, dc.dc_id, lines, 0, money
            )
        if not backordered:
            return self._reserve_and_store(
                draft.po_id,
                store.store_id,
                dc.dc_id,
                lines,
                immediate_cost,
                money,
                expires_at=expires_at,
                stamp=stamp,
            )
        immediate_id = f"{draft.po_id}{SPLIT_IMMEDIATE_SUFFIX}"
        backorder_id = f"{draft.po_id}{SPLIT_BACKORDER_SUFFIX}"
        self._require_free_po_id(immediate_id)
        self._require_free_po_id(backorder_id)
        self._reserve_and_store(
            immediate_id,
            store.store_id,
            dc.dc_id,
            immediate,
            immediate_cost,
            money,
            expires_at=expires_at,
            stamp=stamp,
        )
        self._store_backorder(
            backorder_id,
            store.store_id,
            dc.dc_id,
            backordered,
            lines_original_cost(backordered),
            money,
        )
        return self._orders.add(
            PurchaseOrder(
                po_id=draft.po_id,
                store_id=store.store_id,
                dc_id=dc.dc_id,
                status=PO_STATUS_SPLIT,
                total_cost=money.base_amount(immediate_cost),
                lines=lines,
                children=(immediate_id, backorder_id),
                money=money,
                original_total_cost=immediate_cost,
            )
        )

    def _reserve_and_store(
        self,
        po_id: str,
        store_id: str,
        dc_id: str,
        lines: Sequence[PoLine],
        original_total_cost: int,
        money: PoMoney,
        *,
        expires_at: str | None = None,
        stamp: MovementStamp,
        charges: tuple[CreditCharge, ...] | None = None,
        substitutions: tuple[SubstitutionEntry, ...] | None = None,
    ) -> PurchaseOrder:
        """Reserve `lines`, charge each supplier's bucket and store one RESERVED PO.

        A split submission calls this only for the immediately reservable part,
        so the reserved event names the PO that actually holds the reservation:
        the plain PO, or its `-A` child. A substitute-aware submission passes the
        charges its plan priced (a substitute bills for the original-equivalent
        EACH it covers, not per substitute EACH), so the PO records exactly what
        was charged and a later refund reverses the very same buckets. Every
        amount it reports and appends is the base-currency (USD) figure the
        order locked at its FX rate.
        """
        resolved_charges = (
            charges_of(lines, money) if charges is None else charges
        )
        total_cost = money.base_amount(original_total_cost)
        self._ledger.record_reservations(
            dc_id, line_quantities(lines), meta=stamp.for_entity(po_id)
        )
        self._credit.charge_all(store_id, resolved_charges)
        order = self._orders.add(
            PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=PO_STATUS_RESERVED,
                total_cost=total_cost,
                lines=tuple(lines),
                expires_at=expires_at,
                credit_charges=resolved_charges,
                substitutions=substitutions,
                money=money,
                original_total_cost=original_total_cost,
            )
        )
        self._outbox.append(
            event_type=EVENT_PO_RESERVED,
            entity_id=order.po_id,
            store_id=store_id,
            dc_id=dc_id,
            sku_id=single_sku_id(line.sku_id for line in lines),
            quantity_each=total_each(lines),
            amount=total_cost,
        )
        return order

    def _store_backorder(
        self,
        po_id: str,
        store_id: str,
        dc_id: str,
        lines: Sequence[PoLine],
        original_total_cost: int,
        money: PoMoney,
    ) -> PurchaseOrder:
        """Store a BACKORDERED PO: priced, but with no ledger or credit effect."""
        return self._orders.add(
            PurchaseOrder(
                po_id=po_id,
                store_id=store_id,
                dc_id=dc_id,
                status=PO_STATUS_BACKORDERED,
                total_cost=money.base_amount(original_total_cost),
                lines=tuple(lines),
                money=money,
                original_total_cost=original_total_cost,
            )
        )

    def _resolve_dc(
        self,
        store_id: str,
        explicit_dc: Dc | None,
        lines: Sequence[PoLine],
        allow_cross_region: bool,
    ) -> Dc:
        """Pick the requested DC, or the first eligible affinity DC for the PO."""
        if explicit_dc is not None:
            self._require_unfrozen(explicit_dc.dc_id, lines)
            return explicit_dc
        candidates = self._candidate_dcs(store_id, allow_cross_region)
        for dc in candidates:
            if self._frozen_location(dc.dc_id, lines) is not None:
                continue
            if self._can_fulfil(dc.dc_id, lines):
                return dc
        raise no_eligible_dc(store_id, _dc_ids(candidates))

    def _resolve_split_dc(
        self,
        store_id: str,
        explicit_dc: Dc | None,
        lines: Sequence[PoLine],
        allow_cross_region: bool,
    ) -> Dc:
        """Pick the requested DC, or the non-frozen candidate serving most EACH.

        Ties fall back to the affinity order, so the choice stays deterministic.
        """
        if explicit_dc is not None:
            self._require_unfrozen(explicit_dc.dc_id, lines)
            return explicit_dc
        candidates = self._candidate_dcs(store_id, allow_cross_region)
        best: Dc | None = None
        best_score = -1
        for dc in candidates:
            if self._frozen_location(dc.dc_id, lines) is not None:
                continue
            score = total_each(self._partition(dc.dc_id, lines)[0])
            if score > best_score:
                best, best_score = dc, score
        if best is None:
            raise no_eligible_dc(store_id, _dc_ids(candidates))
        return best

    def _candidate_dcs(
        self, store_id: str, allow_cross_region: bool
    ) -> tuple[Dc, ...]:
        """Return the affinity DCs a store PO may be routed to, region-filtered.

        A store with no assigned region — or a request that allows cross-region
        trading — keeps every affinity DC; otherwise only the DCs of the store's
        own region remain candidates.
        """
        affinity = self._affinity.require(store_id)
        dcs = tuple(
            self._master_data.require_dc(dc_id) for dc_id in affinity.dc_priority
        )
        store_region = self._regions.region_of(store_id)
        if allow_cross_region or store_region is None:
            return dcs
        return tuple(
            dc for dc in dcs if not region_conflicts(store_region, dc.region)
        )

    def _require_regional_access(
        self, store_id: str, explicit_dc: Dc | None, draft: PoDraft
    ) -> None:
        """Reject an explicitly requested DC outside the store's assigned region."""
        if explicit_dc is None:
            return
        require_store_region_access(
            store_id,
            self._regions.region_of(store_id),
            explicit_dc.region,
            allow_cross_region=draft.allow_cross_region,
        )

    def _partition(
        self, dc_id: str, lines: Sequence[PoLine]
    ) -> tuple[tuple[PoLine, ...], tuple[PoLine, ...]]:
        """Split aggregated lines into immediately reservable and backordered parts.

        The immediate part is floored to a whole multiple of each SKU's
        `order_multiple_each`, so the shortfall (including any sub-multiple
        remainder) is what gets backordered. Stock taken by one line is deducted
        before the next line for the same SKU is planned.
        """
        bucket = dc_available_bucket(dc_id)
        remaining: dict[str, int] = {}
        immediate: list[PoLine] = []
        backordered: list[PoLine] = []
        for line in lines:
            if line.sku_id not in remaining:
                remaining[line.sku_id] = max(
                    0, self._ledger.balance(bucket, line.sku_id)
                )
            available = remaining[line.sku_id]
            multiple = self._order_rules.order_multiple_each(line.sku_id)
            reservable = floor_to_multiple(
                min(available, line.quantity_each), multiple
            )
            remaining[line.sku_id] = available - reservable
            if reservable > 0:
                immediate.append(replace(line, quantity_each=reservable))
            shortfall = line.quantity_each - reservable
            if shortfall > 0:
                backordered.append(replace(line, quantity_each=shortfall))
        return tuple(immediate), tuple(backordered)

    def _require_order_multiples(self, lines: Sequence[PoLine]) -> None:
        """Reject a PO whose aggregated per-SKU EACH breaks an order multiple."""
        for line in lines:
            require_exact_multiple(
                line.quantity_each,
                self._order_rules.order_multiple_each(line.sku_id),
                f"quantity_each for {line.sku_id}",
            )

    def _require_active_skus(self, lines: Sequence[PoLine]) -> None:
        """Reject a new PO that references a discontinued SKU."""
        for line in lines:
            self._lifecycle.require_active(line.sku_id)

    def _require_free_po_id(self, po_id: str) -> None:
        """Reject an already-stored PO id before anything else is mutated."""
        if self._orders.exists(po_id):
            raise duplicate_id("po", po_id)

    def _require_unfrozen(self, dc_id: str, lines: Sequence[PoLine]) -> None:
        """Reject a PO touching any `(dc_id, sku_id)` frozen after ledger drift."""
        frozen_sku = self._frozen_location(dc_id, lines)
        if frozen_sku is not None:
            raise location_frozen(dc_id, frozen_sku)

    def _frozen_location(self, dc_id: str, lines: Sequence[PoLine]) -> str | None:
        """Return the first PO SKU frozen at `dc_id`, or None when none is."""
        for line in lines:
            if self._freezes.is_frozen(dc_id, line.sku_id):
                return line.sku_id
        return None

    def _can_fulfil(self, dc_id: str, lines: Sequence[PoLine]) -> bool:
        """Report whether `dc_id` holds enough AVAILABLE stock for every PO line."""
        bucket = dc_available_bucket(dc_id)
        needed: dict[str, int] = {}
        for line in lines:
            needed[line.sku_id] = needed.get(line.sku_id, 0) + line.quantity_each
        return all(
            self._ledger.balance(bucket, sku_id) >= quantity_each
            for sku_id, quantity_each in needed.items()
        )

    def _aggregate_lines(self, requested: Sequence[RequestedLine]) -> tuple[PoLine, ...]:
        """Convert to EACH and sum repeated SKUs, preserving first-seen order."""
        return aggregate_requested_lines(
            self._master_data, self._vendor_packs, requested
        )


def aggregate_requested_lines(
    master_data: MasterData,
    vendor_packs: VendorPackService,
    requested: Sequence[RequestedLine],
) -> tuple[PoLine, ...]:
    """Convert request lines to EACH and sum repeated lines in first-seen order.

    Each line converts with its own supplier's pack configuration, so an invalid
    or unlinked line supplier rejects the whole request before any ledger, credit
    or book state is touched. Lines are summed per `(sku_id, supplier_id)` so one
    PO can carry the same SKU from two suppliers without mixing their credit
    buckets. Shared by PO submission and PO amendment.
    """
    quantities: dict[tuple[str, str], int] = {}
    for line in requested:
        sku = master_data.require_sku(line.sku_id)
        pack = vendor_packs.resolve(sku, line.supplier_id)
        quantity_each = convert_to_each(pack, line.quantity, line.unit)
        key = (sku.sku_id, line_supplier_id(sku, line.supplier_id))
        quantities[key] = quantities.get(key, 0) + quantity_each
    return tuple(
        PoLine(sku_id=sku_id, quantity_each=quantity_each, supplier_id=supplier_id)
        for (sku_id, supplier_id), quantity_each in quantities.items()
    )


def _dc_ids(dcs: Sequence[Dc]) -> tuple[str, ...]:
    """List the ids of candidate DCs, as the `no_eligible_dc` error reports them."""
    return tuple(dc.dc_id for dc in dcs)


def line_supplier_id(sku: Sku, supplier_id: str | None) -> str:
    """Return a line's supplier: its own override, else the SKU's registered one."""
    return supplier_id if supplier_id is not None else sku.supplier_id


def supplier_charges(lines: Sequence[PoLine]) -> tuple[CreditCharge, ...]:
    """Price `lines` separately per supplier, in first-seen supplier order.

    Each line prices itself at its own `unit_price`, so a PO carrying several
    price-list-priced SKUs bills every supplier for exactly what its lines cost.
    This is the only place a PO's cost is split across `(store, supplier)` credit
    buckets, so every reservation path charges exactly what the matching refund
    path reverses. Amounts are in the PO's own currency; `base_charges` converts
    them to the base currency the credit book holds.
    """
    totals: dict[str, int] = {}
    for line in lines:
        totals[line.supplier_id] = (
            totals.get(line.supplier_id, 0) + line.quantity_each * line.unit_price
        )
    return tuple(
        CreditCharge(supplier_id=supplier_id, amount=amount)
        for supplier_id, amount in totals.items()
    )


def base_charges(
    charges: Sequence[CreditCharge], fx_rate_ppm: int
) -> tuple[CreditCharge, ...]:
    """Convert per-supplier charges into the base currency at one locked rate.

    Credit limits, credit usage and every refund live in base USD, so each
    supplier's charge is converted once with the PO's locked rate and the very
    same figure is what a later cancellation, expiry or amendment reverses.
    """
    return tuple(
        CreditCharge(
            supplier_id=charge.supplier_id,
            amount=convert_to_base(charge.amount, fx_rate_ppm),
        )
        for charge in charges
    )


def charges_of(lines: Sequence[PoLine], money: PoMoney) -> tuple[CreditCharge, ...]:
    """Price `lines` per supplier and convert to base at the order's locked rate."""
    return base_charges(supplier_charges(lines), money.fx_rate_ppm)


def lines_original_cost(lines: Sequence[PoLine]) -> int:
    """Total `lines` in the PO's own currency: every EACH at its line price."""
    return sum(line.quantity_each * line.unit_price for line in lines)


def line_unit_price(lines: Sequence[PoLine], sku_id: str) -> int:
    """Return the per-EACH price of `sku_id`'s first line, or 0 when absent."""
    for line in lines:
        if line.sku_id == sku_id:
            return line.unit_price
    return 0


def charge_reductions(
    before: Sequence[CreditCharge], after: Sequence[CreditCharge]
) -> tuple[CreditCharge, ...]:
    """Return the per-supplier reduction from a `before` charge to an `after` one."""
    remaining = {charge.supplier_id: charge.amount for charge in after}
    reductions: list[CreditCharge] = []
    for charge in before:
        reduction = charge.amount - remaining.pop(charge.supplier_id, 0)
        if reduction > 0:
            reductions.append(
                CreditCharge(supplier_id=charge.supplier_id, amount=reduction)
            )
    return tuple(reductions)


def serialized_lines(lines: Sequence[PoLine]) -> list[dict[str, Any]]:
    """Render PO lines per SKU, summing any supplier split in first-seen order.

    Internal lines keep their supplier so each one charges the right credit
    bucket; the serialized contract still reports one entry per SKU. This is the
    only owner of a line's serialized shape.
    """
    totals: dict[str, int] = {}
    for line in lines:
        totals[line.sku_id] = totals.get(line.sku_id, 0) + line.quantity_each
    return [
        {"sku_id": sku_id, "quantity_each": quantity_each}
        for sku_id, quantity_each in totals.items()
    ]


def total_each(lines: Sequence[PoLine]) -> int:
    """Sum the EACH quantity of every line."""
    return sum(line.quantity_each for line in lines)


def line_quantity_each(lines: Sequence[PoLine], sku_id: str) -> int:
    """Total the EACH quantity every line carrying `sku_id` contributes.

    Zero means the SKU is not on the order at all, since stored lines always
    carry a positive quantity.
    """
    return sum(line.quantity_each for line in lines if line.sku_id == sku_id)


def line_quantities(lines: Sequence[PoLine]) -> list[tuple[str, int]]:
    """Express lines as the `(sku_id, quantity_each)` pairs the ledger moves."""
    return [(line.sku_id, line.quantity_each) for line in lines]
