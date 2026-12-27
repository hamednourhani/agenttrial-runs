"""Domain error type used across every domain module.

Domain functions raise :class:`DomainError`; the thin routing layer in
``system.py`` converts it into the public failure envelope.
"""


class DomainError(Exception):
    """A business/validation failure carrying a short error code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message
