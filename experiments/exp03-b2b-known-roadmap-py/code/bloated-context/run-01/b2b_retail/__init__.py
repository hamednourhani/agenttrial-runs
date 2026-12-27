"""B2B retail system package.

Exposes the single public entry point used to build isolated system instances.
"""

from __future__ import annotations

from b2b_retail.creator import create_system

__all__ = ["create_system"]
