"""b2b_retail — in-memory B2B retail domain library.

Usage::

    import b2b_retail
    system = b2b_retail.create_system()
    system.handle({"op": "register_supplier", "supplier_id": "SUP-1", "name": "Acme"})
"""

from .system import RetailSystem

__all__ = ["create_system", "RetailSystem"]


def create_system():
    """Return a fresh, fully isolated system instance."""
    return RetailSystem()
