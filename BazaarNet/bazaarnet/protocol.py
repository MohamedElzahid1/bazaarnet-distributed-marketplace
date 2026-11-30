"""BazaarNet Application Protocol (BZN/1.0).

Every reply sent by the server uses the same JSON envelope:

    {
      "protocol": "BZN/1.0",
      "status":   "OK" | "ERROR",
      "code":     "<RESULT CODE>",
      "message":  "<human readable text>",
      "data":     { ... }            # only present on success
    }
"""
import datetime
import decimal

from flask import jsonify
from flask.json.provider import DefaultJSONProvider

PROTOCOL_VERSION = "BZN/1.0"

# result code -> default HTTP status
ERROR_CODES = {
    "VALIDATION_ERROR": 400,
    "AUTH_REQUIRED": 401,
    "INVALID_CREDENTIALS": 401,
    "SESSION_EXPIRED": 401,
    "FORBIDDEN": 403,
    "NOT_FOUND": 404,
    "USERNAME_TAKEN": 409,
    "EMAIL_TAKEN": 409,
    "INSUFFICIENT_FUNDS": 409,
    "OUT_OF_STOCK": 409,
    "PRICE_CHANGED": 409,
    "CANNOT_BUY_OWN_ITEM": 409,
    "ITEM_NOT_AVAILABLE": 409,
    "CONFLICT": 409,
    "ACCOUNT_LOCKED": 423,
    "NODE_UNAVAILABLE": 503,
    "TRANSACTION_ABORTED": 503,
    "INTERNAL_ERROR": 500,
}


class ApiError(Exception):
    def __init__(self, code: str, message: str, http_status: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status or ERROR_CODES.get(code, 400)


def ok(data=None, message="Success", code="OK", http_status=200):
    body = {"protocol": PROTOCOL_VERSION, "status": "OK", "code": code,
            "message": message, "data": data if data is not None else {}}
    resp = jsonify(body)
    resp.status_code = http_status
    return resp


def error(err: ApiError):
    body = {"protocol": PROTOCOL_VERSION, "status": "ERROR", "code": err.code,
            "message": err.message}
    resp = jsonify(body)
    resp.status_code = err.http_status
    return resp


class BazaarJSONProvider(DefaultJSONProvider):
    """Serialises DECIMAL money values and DATETIME columns."""

    @staticmethod
    def default(o):
        if isinstance(o, decimal.Decimal):
            return float(o)
        if isinstance(o, (datetime.datetime, datetime.date)):
            return o.isoformat(sep=" ") if isinstance(o, datetime.datetime) else o.isoformat()
        return DefaultJSONProvider.default(o)
