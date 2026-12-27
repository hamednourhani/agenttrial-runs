"""Cross-cutting request validation helpers.

All integer quantities / counts / monetary amounts must be *strict* Python
ints (``type(value) is int``) -- booleans, floats and strings are rejected.
Dates must be strict 10-character ISO calendar dates (``YYYY-MM-DD``).
"""

import datetime
import re

from .constants import UNITS
from .errors import ApiError, UNSUPPORTED_UNIT, VALIDATION_ERROR

_ISO_DATE_PATTERN = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def require_field(request, key):
    if not isinstance(request, dict):
        raise ApiError(VALIDATION_ERROR, "request must be a dict")
    if key not in request:
        raise ApiError(VALIDATION_ERROR, "missing required field: {}".format(key))
    return request[key]


def require_non_empty_str(request, key):
    value = require_field(request, key)
    return check_non_empty_str(value, key)


def check_non_empty_str(value, field):
    if not isinstance(value, str):
        raise ApiError(VALIDATION_ERROR, "{} must be a string".format(field))
    if not value.strip():
        raise ApiError(VALIDATION_ERROR, "{} must be a non-empty string".format(field))
    return value


def optional_non_empty_str(request, key):
    """Validate an optional string field; absent / ``None`` yields ``None``."""
    value = request.get(key) if isinstance(request, dict) else None
    if value is None:
        return None
    return check_non_empty_str(value, key)


def require_strict_int(request, key, minimum=None):
    value = require_field(request, key)
    if type(value) is not int:
        raise ApiError(
            VALIDATION_ERROR, "{} must be an integer (got {})".format(key, type(value).__name__)
        )
    if minimum is not None and value < minimum:
        raise ApiError(VALIDATION_ERROR, "{} must be >= {}".format(key, minimum))
    return value


def optional_strict_int(request, key, default, minimum=None):
    """Validate an optional strict-int field; an absent key yields ``default``."""
    if not isinstance(request, dict):
        raise ApiError(VALIDATION_ERROR, "request must be a dict")
    if key not in request:
        return default
    value = request[key]
    if type(value) is not int:
        raise ApiError(
            VALIDATION_ERROR, "{} must be an integer (got {})".format(key, type(value).__name__)
        )
    if minimum is not None and value < minimum:
        raise ApiError(VALIDATION_ERROR, "{} must be >= {}".format(key, minimum))
    return value


def check_iso_date(value, field):
    """Validate a strict 10-character ISO calendar date (``YYYY-MM-DD``)."""
    if not isinstance(value, str):
        raise ApiError(
            VALIDATION_ERROR,
            "{} must be an ISO date string (YYYY-MM-DD)".format(field),
        )
    if not _ISO_DATE_PATTERN.match(value):
        raise ApiError(
            VALIDATION_ERROR,
            "{} must be a 10-character ISO date (YYYY-MM-DD): {!r}".format(field, value),
        )
    year = int(value[0:4])
    month = int(value[5:7])
    day = int(value[8:10])
    try:
        datetime.date(year, month, day)
    except ValueError:
        raise ApiError(
            VALIDATION_ERROR,
            "{} is not a valid calendar date: {}".format(field, value),
        )
    return value


def require_iso_date(request, key):
    return check_iso_date(require_field(request, key), key)


def optional_iso_date(request, key):
    """Validate an optional date field; absent / ``None`` yields ``None``."""
    value = request.get(key) if isinstance(request, dict) else None
    if value is None:
        return None
    return check_iso_date(value, key)


def require_enum_str(request, key, allowed, code=VALIDATION_ERROR):
    value = require_field(request, key)
    if not isinstance(value, str):
        raise ApiError(VALIDATION_ERROR, "{} must be a string".format(key))
    if value not in allowed:
        raise ApiError(code, "{} must be one of {}".format(key, list(allowed)))
    return value


def require_unit(request, key="unit"):
    return require_enum_str(request, key, UNITS, code=UNSUPPORTED_UNIT)
