"""Shared shipment coordination between WMS dispatch and store receipts.

Store receipt events may arrive before the matching WMS dispatch (out of
order).  This small registry keeps the shipment ids that tie both event
streams together without polluting the public PO record.
"""


class ShipmentState:
    """Per-system map of dispatched / pending-receipt shipment ids by PO."""

    def __init__(self):
        self._dispatched = {}
        self._pending = {}

    # ------------------------------------------------------------ dispatched
    def record_dispatch(self, po_id, shipment_id):
        self._dispatched[po_id] = shipment_id
        self._pending.pop(po_id, None)

    def dispatched_shipment(self, po_id):
        return self._dispatched.get(po_id)

    # ------------------------------------------------------ pending receipts
    def record_pending_receipt(self, po_id, shipment_id):
        self._pending[po_id] = shipment_id

    def pending_shipment(self, po_id):
        return self._pending.get(po_id)

    def clear_pending_receipt(self, po_id):
        self._pending.pop(po_id, None)
