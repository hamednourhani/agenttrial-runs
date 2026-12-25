"""SKU lifecycle (discontinuation) and substitution rules.

`SkuLifecycleBook` alone owns which SKUs are `DISCONTINUED` and what replaces
them; `SubstitutionBook` alone owns the ordered substitute priority list of each
SKU. `LifecycleService` validates both administrative operations and is the one
owner of the rules built on them: the tradable availability of a SKU at a DC
(zero while retired or frozen), the substitute-inclusive availability the ATP
read sums, and the substitution plan a `submit_po` with `allow_substitution`
applies.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from b2b_retail.credit import CreditCharge
from b2b_retail.errors import insufficient_stock, invalid_request, invalid_state
from b2b_retail.ledger import StockLedger, dc_available_bucket
from b2b_retail.master_data import MasterData
from b2b_retail.order_rules import OrderRulesService, floor_to_multiple
from b2b_retail.reconciliation import FreezeRegistry

SKU_STATUS_ACTIVE = "ACTIVE"
SKU_STATUS_DISCONTINUED = "DISCONTINUED"

# A SKU is tradable only while it is active; that is the sole allowed source
# status of every lifecycle transition.
TRADABLE_STATUSES: tuple[str, ...] = (SKU_STATUS_ACTIVE,)


@dataclass(frozen=True)
class SkuLifecycle:
    """One SKU's lifecycle status and the SKU that replaces it, if any."""

    sku_id: str
    status: str
    replacement_sku_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "status": self.status,
            "replacement_sku_id": self.replacement_sku_id,
        }


@dataclass(frozen=True)
class DiscontinueSkuDraft:
    """A shape-validated `discontinue_sku` request, before business rules."""

    sku_id: str
    replacement_sku_id: str | None = None


@dataclass(frozen=True)
class Substitute:
    """One substitute SKU and how many of its EACH fulfil one original EACH."""

    sku_id: str
    ratio: int

    def to_dict(self) -> dict[str, Any]:
        return {"sku_id": self.sku_id, "ratio": self.ratio}


@dataclass(frozen=True)
class SubstitutionList:
    """One SKU's ordered substitute priority list."""

    sku_id: str
    substitutes: tuple[Substitute, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sku_id": self.sku_id,
            "substitutes": [substitute.to_dict() for substitute in self.substitutes],
        }


@dataclass(frozen=True)
class SetSubstitutionDraft:
    """A shape-validated `set_substitution` request, before business rules."""

    sku_id: str
    substitutes: tuple[Substitute, ...]


@dataclass(frozen=True)
class ReservationDemand:
    """One PO line's demand, still expressed in original-equivalent EACH."""

    sku_id: str
    quantity_each: int
    supplier_id: str


@dataclass(frozen=True)
class ReservedPiece:
    """One SKU/quantity a substitution plan actually reserves.

    `priced_equivalent_each` is the original-equivalent EACH the piece is billed
    for: equal to `quantity_each` for stock of the requested SKU, and the
    equivalent units it covers for a substitute (a substitute is charged at the
    original SKU's unit price, not per substitute EACH). `unit_price` is that
    original line's per-EACH price in the PO's own currency.
    """

    sku_id: str
    quantity_each: int
    supplier_id: str
    priced_equivalent_each: int
    unit_price: int = 0


@dataclass(frozen=True)
class SubstitutionEntry:
    """One substitution a plan made: what was short and what fills it."""

    original_sku_id: str
    substitute_sku_id: str
    original_equiv_each: int
    substitute_each: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_sku_id": self.original_sku_id,
            "substitute_sku_id": self.substitute_sku_id,
            "original_equiv_each": self.original_equiv_each,
            "substitute_each": self.substitute_each,
        }


@dataclass(frozen=True)
class SubstitutionPlan:
    """What a substitute-aware PO reservation moves, charges and reports."""

    pieces: tuple[ReservedPiece, ...]
    charges: tuple[CreditCharge, ...]
    substitutions: tuple[SubstitutionEntry, ...]
    total_cost: int


class SkuLifecycleBook:
    """Owns the lifecycle status of every retired SKU; one instance per system."""

    def __init__(self) -> None:
        self._records: dict[str, SkuLifecycle] = {}

    def record(self, lifecycle: SkuLifecycle) -> SkuLifecycle:
        """Store one SKU's new lifecycle record."""
        self._records[lifecycle.sku_id] = lifecycle
        return lifecycle

    def record_of(self, sku_id: str) -> SkuLifecycle:
        """Return the stored record, or an `ACTIVE` one for a live SKU."""
        stored = self._records.get(sku_id)
        if stored is None:
            return SkuLifecycle(sku_id=sku_id, status=SKU_STATUS_ACTIVE)
        return stored

    def status_of(self, sku_id: str) -> str:
        """Return the SKU's lifecycle status (`ACTIVE` until it is retired)."""
        return self.record_of(sku_id).status

    def is_discontinued(self, sku_id: str) -> bool:
        """Report whether the SKU has been discontinued."""
        return self.status_of(sku_id) == SKU_STATUS_DISCONTINUED


class SubstitutionBook:
    """Owns every configured substitute priority list; one instance per system."""

    def __init__(self) -> None:
        self._lists: dict[str, tuple[Substitute, ...]] = {}

    def set(
        self, sku_id: str, substitutes: Sequence[Substitute]
    ) -> tuple[Substitute, ...]:
        """Replace one SKU's priority list wholesale and return what was stored."""
        stored = tuple(substitutes)
        self._lists[sku_id] = stored
        return stored

    def substitutes_for(self, sku_id: str) -> tuple[Substitute, ...]:
        """Return one SKU's substitutes in priority order (empty when none)."""
        return self._lists.get(sku_id, ())


class LifecycleService:
    """Owns SKU discontinuation, substitution lists and the rules built on them."""

    def __init__(
        self,
        master_data: MasterData,
        ledger: StockLedger,
        freezes: FreezeRegistry,
        status: SkuLifecycleBook,
        substitutions: SubstitutionBook,
        order_rules: OrderRulesService,
    ) -> None:
        self._master_data = master_data
        self._ledger = ledger
        self._freezes = freezes
        self._status = status
        self._substitutions = substitutions
        self._order_rules = order_rules

    # -- administrative operations -----------------------------------------
    def discontinue(self, draft: DiscontinueSkuDraft) -> SkuLifecycle:
        """Retire one registered SKU, optionally naming the SKU that replaces it."""
        sku = self._master_data.require_sku(draft.sku_id)
        self.require_active(sku.sku_id)
        replacement_sku_id = self._require_replacement(
            sku.sku_id, draft.replacement_sku_id
        )
        return self._status.record(
            SkuLifecycle(
                sku_id=sku.sku_id,
                status=SKU_STATUS_DISCONTINUED,
                replacement_sku_id=replacement_sku_id,
            )
        )

    def set_substitution(self, draft: SetSubstitutionDraft) -> SubstitutionList:
        """Replace one registered SKU's ordered substitute priority list."""
        sku = self._master_data.require_sku(draft.sku_id)
        self._require_valid_substitutes(sku.sku_id, draft.substitutes)
        stored = self._substitutions.set(sku.sku_id, draft.substitutes)
        return SubstitutionList(sku_id=sku.sku_id, substitutes=stored)

    # -- lifecycle reads ----------------------------------------------------
    def is_discontinued(self, sku_id: str) -> bool:
        """Report whether a SKU has been discontinued."""
        return self._status.is_discontinued(sku_id)

    def require_active(self, sku_id: str) -> None:
        """Reject a new order for a discontinued SKU with `INVALID_STATE`."""
        if not self._status.is_discontinued(sku_id):
            return
        raise invalid_state(
            "sku", sku_id, SKU_STATUS_DISCONTINUED, TRADABLE_STATUSES
        )

    def substitutes_for(self, sku_id: str) -> tuple[Substitute, ...]:
        """Return one SKU's configured substitutes in priority order."""
        return self._substitutions.substitutes_for(sku_id)

    def tradable_available_each(self, dc_id: str, sku_id: str) -> int:
        """Available EACH of `sku_id` at `dc_id`, or zero while retired/frozen.

        This is the single owner of "can this SKU's stock still be promised":
        discontinued stock and a frozen location are both untradable.
        """
        if self._status.is_discontinued(sku_id) or self._freezes.is_frozen(
            dc_id, sku_id
        ):
            return 0
        return max(0, self._ledger.balance(dc_available_bucket(dc_id), sku_id))

    def substitute_available_equiv_each(self, dc_id: str, sku_id: str) -> int:
        """Sum `available // ratio` over every tradable substitute of `sku_id`."""
        return sum(
            self.tradable_available_each(dc_id, substitute.sku_id)
            // substitute.ratio
            for substitute in self._substitutions.substitutes_for(sku_id)
        )

    # -- substitute-aware reservation --------------------------------------
    def plan_substitution(
        self,
        dc_id: str,
        demands: Sequence[ReservationDemand],
        unit_prices: Mapping[tuple[str, str], int],
    ) -> SubstitutionPlan:
        """Plan reserving `demands`, filling any shortage from the substitutes.

        Each demand takes its own SKU's tradable stock first (floored to that
        SKU's `order_multiple_each`), then the shortage is covered by the
        configured substitutes in priority order. Nothing is written here: the
        plan names every piece to reserve, the per-supplier credit it costs and
        the substitutions it made, so the caller can check credit first and then
        apply the whole plan atomically. Any uncovered shortage raises
        `INSUFFICIENT_STOCK`, leaving the caller's request untouched.

        `unit_prices` holds the per-EACH price of every demand keyed by its
        `(sku_id, supplier_id)`: a substitute is billed at the price of the
        original line it fills, for the equivalent EACH it covers.
        """
        consumed: dict[str, int] = {}
        pieces: list[ReservedPiece] = []
        substitutions: list[SubstitutionEntry] = []
        for demand in demands:
            unit_price = unit_prices[(demand.sku_id, demand.supplier_id)]
            take_original = self._take_original(dc_id, demand, consumed)
            if take_original > 0:
                self._consume(consumed, demand.sku_id, take_original)
                pieces.append(
                    ReservedPiece(
                        sku_id=demand.sku_id,
                        quantity_each=take_original,
                        supplier_id=demand.supplier_id,
                        priced_equivalent_each=take_original,
                        unit_price=unit_price,
                    )
                )
            remaining_equiv = demand.quantity_each - take_original
            for substitute in self._substitutions.substitutes_for(demand.sku_id):
                if remaining_equiv == 0:
                    break
                take_equiv, take_substitute = self._take_substitute(
                    dc_id, substitute, remaining_equiv, consumed
                )
                if take_equiv == 0:
                    continue
                self._consume(consumed, substitute.sku_id, take_substitute)
                pieces.append(
                    ReservedPiece(
                        sku_id=substitute.sku_id,
                        quantity_each=take_substitute,
                        supplier_id=self._supplier_of(substitute.sku_id),
                        priced_equivalent_each=take_equiv,
                        unit_price=unit_price,
                    )
                )
                substitutions.append(
                    SubstitutionEntry(
                        original_sku_id=demand.sku_id,
                        substitute_sku_id=substitute.sku_id,
                        original_equiv_each=take_equiv,
                        substitute_each=take_substitute,
                    )
                )
                remaining_equiv -= take_equiv
            if remaining_equiv > 0:
                raise insufficient_stock(
                    dc_available_bucket(dc_id),
                    demand.sku_id,
                    self.tradable_available_each(dc_id, demand.sku_id),
                    demand.quantity_each,
                )
        return SubstitutionPlan(
            pieces=tuple(pieces),
            charges=plan_charges(pieces),
            substitutions=tuple(substitutions),
            total_cost=sum(
                piece.priced_equivalent_each * piece.unit_price for piece in pieces
            ),
        )

    # -- planning helpers ---------------------------------------------------
    def _take_original(
        self,
        dc_id: str,
        demand: ReservationDemand,
        consumed: dict[str, int],
    ) -> int:
        """EACH of the demanded SKU itself that can be reserved right now."""
        available = self._remaining(dc_id, demand.sku_id, consumed)
        return floor_to_multiple(
            min(available, demand.quantity_each),
            self._order_rules.order_multiple_each(demand.sku_id),
        )

    def _take_substitute(
        self,
        dc_id: str,
        substitute: Substitute,
        remaining_equiv: int,
        consumed: dict[str, int],
    ) -> tuple[int, int]:
        """Return the `(equivalent, substitute)` EACH one substitute can cover.

        The equivalent units are capped by both the remaining shortage and the
        substitute's own stock, then floored so the substitute quantity is a
        whole multiple of that substitute's `order_multiple_each`.
        """
        available = self._remaining(dc_id, substitute.sku_id, consumed)
        take_equiv = min(remaining_equiv, available // substitute.ratio)
        take_substitute = floor_to_multiple(
            take_equiv * substitute.ratio,
            self._order_rules.order_multiple_each(substitute.sku_id),
        )
        take_equiv = take_substitute // substitute.ratio
        return take_equiv, take_equiv * substitute.ratio

    def _remaining(
        self, dc_id: str, sku_id: str, consumed: dict[str, int]
    ) -> int:
        """Tradable EACH of `sku_id` still unclaimed by this plan."""
        return max(
            0, self.tradable_available_each(dc_id, sku_id) - consumed.get(sku_id, 0)
        )

    def _consume(
        self, consumed: dict[str, int], sku_id: str, quantity_each: int
    ) -> None:
        """Claim `quantity_each` of `sku_id` for the rest of this plan."""
        consumed[sku_id] = consumed.get(sku_id, 0) + quantity_each

    def _supplier_of(self, sku_id: str) -> str:
        """Return the registered supplier of a substitute SKU."""
        return self._master_data.require_sku(sku_id).supplier_id

    # -- validation helpers -------------------------------------------------
    def _require_replacement(
        self, sku_id: str, replacement_sku_id: str | None
    ) -> str | None:
        """Validate an optional replacement SKU and return its id."""
        if replacement_sku_id is None:
            return None
        if replacement_sku_id == sku_id:
            raise invalid_request("A SKU cannot replace itself.")
        replacement = self._master_data.require_sku(replacement_sku_id)
        self.require_active(replacement.sku_id)
        return replacement.sku_id

    def _require_valid_substitutes(
        self, sku_id: str, substitutes: Sequence[Substitute]
    ) -> None:
        """Reject a substitute list that is empty, self-referential or unusable."""
        if not substitutes:
            raise invalid_request("substitutes must contain at least one entry.")
        seen: set[str] = set()
        for substitute in substitutes:
            if substitute.sku_id == sku_id:
                raise invalid_request("A SKU cannot substitute for itself.")
            if substitute.sku_id in seen:
                raise invalid_request(
                    f"Duplicate substitute SKU: {substitute.sku_id}."
                )
            seen.add(substitute.sku_id)
            substitute_sku = self._master_data.require_sku(substitute.sku_id)
            self.require_active(substitute_sku.sku_id)


def plan_charges(
    pieces: Sequence[ReservedPiece],
) -> tuple[CreditCharge, ...]:
    """Price a plan per supplier in first-seen order.

    A substitute is billed for the original-equivalent EACH it covers, so the
    charge of every piece is `priced_equivalent_each * piece.unit_price` against
    the supplier that actually ships it, in the PO's own currency.
    """
    totals: dict[str, int] = {}
    for piece in pieces:
        totals[piece.supplier_id] = (
            totals.get(piece.supplier_id, 0)
            + piece.priced_equivalent_each * piece.unit_price
        )
    return tuple(
        CreditCharge(supplier_id=supplier_id, amount=amount)
        for supplier_id, amount in totals.items()
    )
