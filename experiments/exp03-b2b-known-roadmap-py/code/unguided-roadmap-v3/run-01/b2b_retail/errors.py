"""Error helpers for the b2b_retail library."""


class ApiError(Exception):
    """Raised internally when a request violates a business rule."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def error_response(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


def ok_response(data):
    return {"ok": True, "data": data}
