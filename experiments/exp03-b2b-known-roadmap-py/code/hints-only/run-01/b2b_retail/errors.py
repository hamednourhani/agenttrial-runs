"""Error types and error codes for the B2B retail system."""


# --- error codes -----------------------------------------------------------
INVALID_REQUEST = "INVALID_REQUEST"
VALIDATION_ERROR = "VALIDATION_ERROR"
UNKNOWN_OPERATION = "UNKNOWN_OPERATION"
DUPLICATE_ID = "DUPLICATE_ID"
NOT_FOUND = "NOT_FOUND"
UNSUPPORTED_UNIT = "UNSUPPORTED_UNIT"
INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"
INVALID_STATE = "INVALID_STATE"
OVER_RECEIPT = "OVER_RECEIPT"
FORBIDDEN = "FORBIDDEN"


class ApiError(Exception):
    """Domain failure that is translated into a failure response envelope."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_response(self):
        return {"ok": False, "error": {"code": self.code, "message": self.message}}
