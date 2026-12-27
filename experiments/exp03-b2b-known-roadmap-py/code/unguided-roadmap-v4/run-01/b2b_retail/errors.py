"""Domain error type used to signal contract rejections."""


class DomainError(Exception):
    """A business-rule or validation rejection with a short canonical code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message
