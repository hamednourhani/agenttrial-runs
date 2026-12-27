"""B2B retail system: in-memory, single-process, standard-library only."""

from .system import System

__all__ = ["create_system", "System"]


def create_system():
    """Return a fresh, isolated system instance."""
    return System()
