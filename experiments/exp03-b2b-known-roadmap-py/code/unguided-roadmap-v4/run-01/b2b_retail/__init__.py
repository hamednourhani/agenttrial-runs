"""B2B retail supply-chain library.

Public entry point::

    import b2b_retail
    system = b2b_retail.create_system()
    response = system.handle({"op": "register_supplier", ...})
"""

from .system import RetailSystem

__all__ = ["create_system", "RetailSystem"]


def create_system():
    """Return a fresh, fully isolated system instance."""
    return RetailSystem()
