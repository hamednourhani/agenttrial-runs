"""b2b_retail - in-memory B2B retail domain library.

Usage::

    import b2b_retail

    system = b2b_retail.create_system()
    response = system.handle({"op": "register_supplier",
                              "supplier_id": "SUP-1",
                              "name": "Acme"})
"""

from .system import OperationError, RetailSystem, create_system

__all__ = ["create_system", "RetailSystem", "OperationError"]
__version__ = "1.0.0"
