"""Security: password hashing, session tokens, authentication and input validation."""
import hashlib
import re
import secrets
from decimal import Decimal, InvalidOperation
from functools import wraps

from flask import current_app, g, request
from werkzeug.security import check_password_hash, generate_password_hash

from .protocol import ApiError

MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 5
MAX_MONEY = Decimal("1000000.00")

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,30}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


# ----------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    # salted PBKDF2-SHA256 with 600 000 iterations
    return generate_password_hash(password, method="pbkdf2:sha256:600000")


def verify_password(stored_hash: str, password: str) -> bool:
    return check_password_hash(stored_hash, password)


# ----------------------------------------------------------------- tokens
def new_token() -> str:
    """256-bit random session token. Only its hash is stored in the database."""
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def require_auth(admin: bool = False):
    """Decorator: resolves the bearer token to a user and stores it in flask.g.user."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            header = request.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                raise ApiError("AUTH_REQUIRED", "Please log in first")
            token = header[7:].strip()
            db = current_app.extensions["bazaar_db"]
            row = db.query_one(
                "central",
                """SELECT d.user_id, d.username, d.email, d.role, d.region, d.home_node,
                          s.expires_at > NOW() AS valid
                     FROM sessions s JOIN user_directory d ON d.user_id = s.user_id
                    WHERE s.token_hash = %s""",
                (token_hash(token),),
            )
            if row is None:
                raise ApiError("AUTH_REQUIRED", "Invalid session, please log in again")
            if not row["valid"]:
                raise ApiError("SESSION_EXPIRED", "Your session has expired, please log in again")
            if admin and row["role"] != "ADMIN":
                raise ApiError("FORBIDDEN", "Administrator privileges are required")
            row.pop("valid")
            g.user = row
            g.token_hash = token_hash(token)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


# ----------------------------------------------------------------- validation
def body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError("VALIDATION_ERROR", "Request body must be a JSON object")
    return data


def v_username(value) -> str:
    value = str(value or "").strip()
    if not USERNAME_RE.match(value):
        raise ApiError("VALIDATION_ERROR",
                       "Username must be 3-30 characters: letters, digits or underscore")
    return value


def v_email(value) -> str:
    value = str(value or "").strip().lower()
    if len(value) > 120 or not EMAIL_RE.match(value):
        raise ApiError("VALIDATION_ERROR", "Please enter a valid e-mail address")
    return value


def v_password(value) -> str:
    value = str(value or "")
    if not (8 <= len(value) <= 64) or not re.search(r"[A-Za-z]", value) \
            or not re.search(r"\d", value):
        raise ApiError("VALIDATION_ERROR",
                       "Password must be 8-64 characters and contain letters and digits")
    return value


def v_text(value, field: str, min_len: int, max_len: int) -> str:
    value = str(value if value is not None else "").strip()
    if not (min_len <= len(value) <= max_len):
        raise ApiError("VALIDATION_ERROR",
                       f"{field} must be between {min_len} and {max_len} characters")
    return value


def v_money(value, field: str = "Amount") -> Decimal:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ApiError("VALIDATION_ERROR", f"{field} must be a number")
    if not amount.is_finite() or amount <= 0 or amount > MAX_MONEY:
        raise ApiError("VALIDATION_ERROR", f"{field} must be between 0.01 and {MAX_MONEY}")
    if amount.as_tuple().exponent < -2:
        raise ApiError("VALIDATION_ERROR", f"{field} can have at most 2 decimal places")
    return amount.quantize(Decimal("0.01"))


def v_int(value, field: str, low: int, high: int) -> int:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        raise ApiError("VALIDATION_ERROR", f"{field} must be a whole number")
    if not (low <= number <= high):
        raise ApiError("VALIDATION_ERROR", f"{field} must be between {low} and {high}")
    return number


def v_uuid(value, field: str = "id") -> str:
    value = str(value or "")
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value):
        raise ApiError("VALIDATION_ERROR", f"Invalid {field}")
    return value
