"""b2b_retail - in-memory B2B retail supply chain library.

Public entry point::

    from b2b_retail import create_system

    system = create_system()
    response = system.handle({"op": "...", ...})
"""

from .system import RetailSystem


def create_system():
    """Return a fresh, isolated system instance."""
    return RetailSystem()


__all__ = ["create_system", "RetailSystem"]
