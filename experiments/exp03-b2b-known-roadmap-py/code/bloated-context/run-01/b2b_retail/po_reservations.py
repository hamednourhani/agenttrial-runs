"""Reservation metadata kept outside the public purchase order payload.

A stored replenishment PO keeps its documented public shape, so the expiry date
and the FEFO lot allocations of its reservation live here instead, in a
per-system repository owned by ``SystemState``.
"""

from __future__ import annotations

from dataclasses import dataclass

from b2b_retail.lots import LotAllocation


@dataclass(frozen=True)
class PoReservation:
    """Immutable reservation metadata of one replenishment purchase order.

    Attributes:
        po_id (str): Purchase order identifier the metadata belongs to.
        expires_at (str | None): Expiry ``YYYY-MM-DD`` date, or ``None`` when
            the reservation never expires.
        lot_allocations (tuple[LotAllocation, ...]): FEFO lot consumptions of
            the reservation, empty for untracked stock reservations.
    """

    po_id: str
    expires_at: str | None = None
    lot_allocations: tuple[LotAllocation, ...] = ()


class PoReservationRepository:
    """Stores reservation metadata per purchase order identifier."""

    def __init__(self) -> None:
        """Create an empty reservation metadata repository.

        Args:
            None.

        Returns:
            None.

        Raises:
            None.
        """
        self._reservations: dict[str, PoReservation] = {}

    def save(self, reservation: PoReservation) -> None:
        """Store the reservation metadata of one purchase order.

        Args:
            reservation (PoReservation): Immutable metadata to remember.

        Returns:
            None.

        Raises:
            None.
        """
        self._reservations[reservation.po_id] = reservation

    def get(self, po_id: str) -> PoReservation | None:
        """Fetch the reservation metadata of one purchase order.

        Args:
            po_id (str): Purchase order identifier to look up.

        Returns:
            PoReservation | None: Immutable metadata, or ``None`` when the
            purchase order holds no reservation metadata.

        Raises:
            None.
        """
        return self._reservations.get(po_id)

    def expires_at(self, po_id: str) -> str | None:
        """Read the expiry date of one reservation.

        Args:
            po_id (str): Purchase order identifier to look up.

        Returns:
            str | None: Expiry ``YYYY-MM-DD`` date, or ``None`` when the
            reservation has no expiry.

        Raises:
            None.
        """
        reservation = self._reservations.get(po_id)
        return reservation.expires_at if reservation is not None else None

    def lot_allocations(self, po_id: str) -> tuple[LotAllocation, ...]:
        """Read the FEFO lot allocations of one reservation.

        Args:
            po_id (str): Purchase order identifier to look up.

        Returns:
            tuple[LotAllocation, ...]: Lot allocations, empty when none.

        Raises:
            None.
        """
        reservation = self._reservations.get(po_id)
        return reservation.lot_allocations if reservation is not None else ()
