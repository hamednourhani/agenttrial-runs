"""b2b_retail: single-process, in-memory B2B retail library.

Public entry point::

    import b2b_retail
    system = b2b_retail.create_system()
    response = system.handle({"op": "...", ...})
"""

from .system import B2BRetailSystem

__all__ = ["B2BRetailSystem", "create_system"]


def create_system():
    """Return a fresh, isolated system instance."""
    return B2BRetailSystem()
